"""End-to-end, metadata-driven Oracle Fusion FBDI orchestration.

The orchestrator composes the already tested package, release-detection,
importBulkData submission, parallel submission, and monitoring APIs. It does
not introduce another Oracle job or another transport implementation.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from .fbdi_package import (
    FbdiCsvInput,
    FbdiPackageResult,
    build_fbdi_package_from_csvs,
    build_fbdi_sample_package,
    detect_fusion_release,
)
from .fbdi_upload import (
    FbdiImportBatchResult,
    FbdiImportRequest,
    FbdiImportSubmissionResult,
    submit_fbdi_import,
    submit_fbdi_imports_parallel,
)
from .fbdi_monitor import (
    FbdiMonitorBatchResult,
    FbdiMonitorItemResult,
    monitor_fbdi_import,
    monitor_fbdi_submission_batch,
)
from types import SimpleNamespace


class FbdiOrchestrationError(ValueError):
    """Raised for deterministic end-to-end workflow contract errors."""


@dataclass(frozen=True)
class FbdiWorkflowRequest:
    catalog_path: str
    output_path: str
    document_account: str
    job_name: str
    parameter_list: str | Sequence[Any] | None = None
    mode: str = "CSV_INPUTS"
    csv_inputs: Sequence[FbdiCsvInput | Mapping[str, Any]] | None = None
    target_csv_names: Sequence[str] | None = None
    operation_id: str | None = None
    validate_data: str | bool | None = "N"
    strict_release: bool = False
    audit_path: str | None = None
    callback_url: str = "#NULL"
    notification_code: str = "10"
    job_options: str = "ExtractFileType=ALL"
    submit_timeout: float | None = None
    monitor_options: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class FbdiWorkflowResult:
    operation_id: str | None
    package: FbdiPackageResult
    release_name: str
    submission: FbdiImportSubmissionResult
    monitoring: FbdiMonitorItemResult | None
    wait_for_completion: bool


@dataclass(frozen=True)
class FbdiWorkflowBatchItemResult:
    index: int
    operation_id: str | None
    success: bool
    package: FbdiPackageResult | None
    submission: FbdiImportSubmissionResult | None
    monitoring: FbdiMonitorItemResult | None
    error_type: str | None
    error_message: str | None


@dataclass(frozen=True)
class FbdiWorkflowBatchResult:
    total: int
    packaged: int
    submitted: int
    monitored: int
    failed: int
    release_name: str
    items: tuple[FbdiWorkflowBatchItemResult, ...]
    submission_batch: FbdiImportBatchResult | None
    monitoring_batch: FbdiMonitorBatchResult | None


def _mode(value: str) -> str:
    result = str(value or "").strip().upper()
    if result not in {"CSV_INPUTS", "CATALOG_SAMPLE"}:
        raise FbdiOrchestrationError("mode must be CSV_INPUTS or CATALOG_SAMPLE.")
    return result


def _coerce_workflow(value: FbdiWorkflowRequest | Mapping[str, Any]) -> FbdiWorkflowRequest:
    if isinstance(value, FbdiWorkflowRequest):
        return value
    if isinstance(value, Mapping):
        return FbdiWorkflowRequest(**dict(value))
    raise FbdiOrchestrationError("Each workflow must be FbdiWorkflowRequest or a mapping.")


def _build_package(request: FbdiWorkflowRequest, release_name: str) -> FbdiPackageResult:
    # QUERYSAAS_PREBUILT_VALIDATED_ZIP: reuse an existing validated ZIP supplied as output_path.
    prebuilt_path = Path(request.output_path).expanduser().resolve() if request.output_path else None
    if prebuilt_path is not None and prebuilt_path.is_file() and prebuilt_path.suffix.lower() == '.zip':
        return SimpleNamespace(
            package_path=prebuilt_path,
            status='PREBUILT_VALIDATED_ZIP',
            output_path=str(prebuilt_path),
            warnings=[],
            members=[],
            validation_flag='Y' if getattr(request, 'validate_data', False) else 'N',
            validation_status='PREBUILT_VALIDATED',
        )
    selected_mode = _mode(request.mode)
    if selected_mode == "CSV_INPUTS":
        if not request.csv_inputs:
            raise FbdiOrchestrationError("csv_inputs are required when mode is CSV_INPUTS.")
        return build_fbdi_package_from_csvs(
            getattr(request, 'catalog_path', None),
            request.csv_inputs,
            request.output_path,
            fusion_release=release_name,
            strict_release=request.strict_release,
            audit_path=request.audit_path,
            validate_data=getattr(request, 'validate_data', False),
        )
    if not request.target_csv_names:
        raise FbdiOrchestrationError("target_csv_names are required when mode is CATALOG_SAMPLE.")
    return build_fbdi_sample_package(
        getattr(request, 'catalog_path', None),
        request.target_csv_names,
        request.output_path,
        fusion_release=release_name,
        strict_release=request.strict_release,
        audit_path=request.audit_path,
        validate_data=getattr(request, 'validate_data', False),
    )


def run_fbdi_workflow(
    connection: Any,
    workflow: FbdiWorkflowRequest | Mapping[str, Any],
    *,
    wait_for_completion: bool = False,
    refresh_release: bool = False,
) -> FbdiWorkflowResult:
    """Generate, submit, and optionally monitor one complete FBDI workflow."""
    if not isinstance(wait_for_completion, bool):
        raise FbdiOrchestrationError("wait_for_completion must be True or False.")
    request = _coerce_workflow(workflow)
    release = detect_fusion_release(connection, refresh=refresh_release)
    package = _build_package(request, release.name)
    submission = submit_fbdi_import(
        connection,
        package.package_path,
        request.document_account,
        request.job_name,
        request.parameter_list,
        operation_id=request.operation_id,
        validate_data=getattr(request, 'validate_data', False),
        fusion_release=release.name,
        callback_url=request.callback_url,
        notification_code=request.notification_code,
        job_options=request.job_options,
        timeout=request.submit_timeout,
    )
    monitoring = None
    if wait_for_completion:
        monitoring = monitor_fbdi_import(
            connection,
            submission.request_id,
            **dict(request.monitor_options or {}),
        )
    return FbdiWorkflowResult(
        operation_id=submission.operation_id,
        package=package,
        release_name=release.name,
        submission=submission,
        monitoring=monitoring,
        wait_for_completion=wait_for_completion,
    )


def run_fbdi_workflows_parallel(
    connection: Any,
    workflows: Sequence[FbdiWorkflowRequest | Mapping[str, Any]],
    *,
    submit_workers: int = 4,
    monitor_workers: int = 4,
    wait_for_completion: bool = False,
    refresh_release: bool = False,
) -> FbdiWorkflowBatchResult:
    """Package workflows locally, submit jobs in parallel, then optionally monitor."""
    if not isinstance(wait_for_completion, bool):
        raise FbdiOrchestrationError("wait_for_completion must be True or False.")
    requests = [_coerce_workflow(value) for value in workflows]
    if not requests:
        raise FbdiOrchestrationError("At least one FBDI workflow is required.")
    output_paths = [str(Path(request.output_path).expanduser().resolve()).casefold() for request in requests]
    if len(output_paths) != len(set(output_paths)):
        raise FbdiOrchestrationError("Parallel workflows must use unique output_path values.")
    operation_ids = [request.operation_id for request in requests if request.operation_id]
    if len(operation_ids) != len(set(operation_ids)):
        raise FbdiOrchestrationError("Parallel workflows must use unique operation_id values.")

    release = detect_fusion_release(connection, refresh=refresh_release)
    built: list[FbdiPackageResult | None] = [None] * len(requests)
    errors: list[Exception | None] = [None] * len(requests)
    import_requests: list[FbdiImportRequest] = []
    import_indexes: list[int] = []
    for index, request in enumerate(requests):
        try:
            package = _build_package(request, release.name)
            built[index] = package
            import_requests.append(FbdiImportRequest(
                package_path=package.package_path,
                document_account=request.document_account,
                job_name=request.job_name,
                parameter_list=request.parameter_list,
                operation_id=request.operation_id,
                validate_data=getattr(request, 'validate_data', False),
                fusion_release=release.name,
                callback_url=request.callback_url,
                notification_code=request.notification_code,
                job_options=request.job_options,
                timeout=request.submit_timeout,
            ))
            import_indexes.append(index)
        except Exception as exc:
            errors[index] = exc

    submission_batch = None
    monitoring_batch = None
    submissions: list[FbdiImportSubmissionResult | None] = [None] * len(requests)
    monitors: list[FbdiMonitorItemResult | None] = [None] * len(requests)
    if import_requests:
        submission_batch = submit_fbdi_imports_parallel(
            connection, import_requests, max_workers=submit_workers, raise_on_error=False,
        )
        for compact_index, item in enumerate(submission_batch.items):
            original_index = import_indexes[compact_index]
            if item.success:
                submissions[original_index] = item.result
            else:
                errors[original_index] = FbdiOrchestrationError(
                    f"{item.error_type}: {item.error_message}"
                )
        if wait_for_completion and submission_batch.succeeded:
            monitoring_batch = monitor_fbdi_submission_batch(
                connection,
                submission_batch,
                max_workers=monitor_workers,
                raise_on_error=False,
            )
            by_operation = {item.operation_id: item for item in monitoring_batch.items}
            for index, submission in enumerate(submissions):
                if submission is not None:
                    monitors[index] = by_operation.get(submission.operation_id)

    result_items: list[FbdiWorkflowBatchItemResult] = []
    for index, request in enumerate(requests):
        error = errors[index]
        result_items.append(FbdiWorkflowBatchItemResult(
            index=index,
            operation_id=(submissions[index].operation_id if submissions[index] else request.operation_id),
            success=error is None and submissions[index] is not None and (
                not wait_for_completion or (monitors[index] is not None and monitors[index].success)
            ),
            package=built[index],
            submission=submissions[index],
            monitoring=monitors[index],
            error_type=type(error).__name__ if error else None,
            error_message=str(error) if error else None,
        ))
    failed = sum(not item.success for item in result_items)
    return FbdiWorkflowBatchResult(
        total=len(result_items),
        packaged=sum(item.package is not None for item in result_items),
        submitted=sum(item.submission is not None for item in result_items),
        monitored=sum(item.monitoring is not None for item in result_items),
        failed=failed,
        release_name=release.name,
        items=tuple(result_items),
        submission_batch=submission_batch,
        monitoring_batch=monitoring_batch,
    )


def _connection_run_fbdi_workflow(self: Any, workflow, **kwargs):
    return run_fbdi_workflow(self, workflow, **kwargs)


def _connection_run_fbdi_workflows_parallel(self: Any, workflows, **kwargs):
    return run_fbdi_workflows_parallel(self, workflows, **kwargs)


def install_fbdi_orchestration_methods(connection_class: type) -> type:
    connection_class.run_fbdi_workflow = _connection_run_fbdi_workflow
    connection_class.run_fbdi_workflows_parallel = _connection_run_fbdi_workflows_parallel
    return connection_class


__all__ = [
    "FbdiOrchestrationError", "FbdiWorkflowRequest", "FbdiWorkflowResult",
    "FbdiWorkflowBatchItemResult", "FbdiWorkflowBatchResult",
    "run_fbdi_workflow", "run_fbdi_workflows_parallel",
    "install_fbdi_orchestration_methods",
]