"""Parallel monitoring for request IDs returned by FBDI importBulkData.

This module submits no jobs. It delegates each request ID to QuerySaaS's
existing monitor_ess_job method and monitors independent requests concurrently
with bounded workers. Timeouts and monitoring errors never resubmit imports.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any, Mapping, Sequence


class FbdiMonitorError(ValueError):
    """Raised for deterministic FBDI monitoring contract errors."""


@dataclass(frozen=True)
class FbdiMonitorRequest:
    request_id: str
    operation_id: str | None = None
    monitor_options: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class FbdiMonitorItemResult:
    index: int
    request_id: str
    operation_id: str | None
    success: bool
    monitor_result: Any
    final_status: str | None
    error_type: str | None
    error_message: str | None
    resubmitted: bool = False


@dataclass(frozen=True)
class FbdiMonitorBatchResult:
    total: int
    completed: int
    failed: int
    max_workers: int
    items: tuple[FbdiMonitorItemResult, ...]


def _required_request_id(value: Any) -> str:
    request_id = str(value or "").strip()
    if not request_id:
        raise FbdiMonitorError("request_id is required.")
    return request_id


def _coerce_request(value: FbdiMonitorRequest | Mapping[str, Any] | str | int) -> FbdiMonitorRequest:
    if isinstance(value, FbdiMonitorRequest):
        return FbdiMonitorRequest(
            request_id=_required_request_id(value.request_id),
            operation_id=value.operation_id,
            monitor_options=value.monitor_options,
        )
    if isinstance(value, Mapping):
        return FbdiMonitorRequest(**dict(value))
    return FbdiMonitorRequest(request_id=_required_request_id(value))


def _extract_status(value: Any) -> str | None:
    names = ("status", "request_status", "phase", "state", "final_status")
    if isinstance(value, Mapping):
        for name in names:
            candidate = value.get(name)
            if candidate not in (None, ""):
                return str(candidate)
    for name in names:
        candidate = getattr(value, name, None)
        if candidate not in (None, ""):
            return str(candidate)
    return None


def monitor_fbdi_import(connection: Any, request_id: str | int, **monitor_options: Any) -> FbdiMonitorItemResult:
    """Monitor one existing import request without submitting another job."""
    request = _required_request_id(request_id)
    monitor = getattr(connection, "monitor_ess_job", None)
    if not callable(monitor):
        raise FbdiMonitorError("FusionConnection has no monitor_ess_job method.")
    try:
        result = monitor(request, **monitor_options)
        return FbdiMonitorItemResult(
            index=0, request_id=request, operation_id=None, success=True,
            monitor_result=result, final_status=_extract_status(result),
            error_type=None, error_message=None, resubmitted=False,
        )
    except Exception as exc:
        return FbdiMonitorItemResult(
            index=0, request_id=request, operation_id=None, success=False,
            monitor_result=None, final_status=None, error_type=type(exc).__name__,
            error_message=str(exc), resubmitted=False,
        )


def monitor_fbdi_imports_parallel(
    connection: Any,
    requests_to_monitor: Sequence[FbdiMonitorRequest | Mapping[str, Any] | str | int],
    *,
    max_workers: int = 4,
    raise_on_error: bool = False,
) -> FbdiMonitorBatchResult:
    """Monitor independent FBDI requests concurrently in input order."""
    if isinstance(max_workers, bool) or not isinstance(max_workers, int) or max_workers < 1 or max_workers > 32:
        raise FbdiMonitorError("max_workers must be an integer from 1 through 32.")
    if not isinstance(raise_on_error, bool):
        raise FbdiMonitorError("raise_on_error must be True or False.")
    requests = [_coerce_request(value) for value in requests_to_monitor]
    if not requests:
        raise FbdiMonitorError("At least one FBDI request ID is required.")
    ids = [request.request_id for request in requests]
    if len(ids) != len(set(ids)):
        raise FbdiMonitorError("Parallel monitoring requires unique request_id values.")
    monitor = getattr(connection, "monitor_ess_job", None)
    if not callable(monitor):
        raise FbdiMonitorError("FusionConnection has no monitor_ess_job method.")

    def execute(index: int, request: FbdiMonitorRequest):
        options = dict(request.monitor_options or {})
        return index, monitor(request.request_id, **options)

    ordered: list[FbdiMonitorItemResult | None] = [None] * len(requests)
    worker_count = min(max_workers, len(requests))
    with ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="querysaas-fbdi-monitor") as executor:
        futures = {executor.submit(execute, index, request): (index, request) for index, request in enumerate(requests)}
        for future in as_completed(futures):
            index, request = futures[future]
            try:
                _, result = future.result()
                ordered[index] = FbdiMonitorItemResult(
                    index=index, request_id=request.request_id,
                    operation_id=request.operation_id, success=True,
                    monitor_result=result, final_status=_extract_status(result),
                    error_type=None, error_message=None, resubmitted=False,
                )
            except Exception as exc:
                ordered[index] = FbdiMonitorItemResult(
                    index=index, request_id=request.request_id,
                    operation_id=request.operation_id, success=False,
                    monitor_result=None, final_status=None,
                    error_type=type(exc).__name__, error_message=str(exc),
                    resubmitted=False,
                )
    completed_items = tuple(item for item in ordered if item is not None)
    failed = sum(not item.success for item in completed_items)
    result = FbdiMonitorBatchResult(
        total=len(completed_items), completed=len(completed_items) - failed,
        failed=failed, max_workers=worker_count, items=completed_items,
    )
    if raise_on_error and failed:
        first = next(item for item in completed_items if not item.success)
        raise FbdiMonitorError(
            f"Parallel FBDI monitoring completed with {failed} failure(s); "
            f"first failure for request {first.request_id}: {first.error_type}: {first.error_message}"
        )
    return result


def monitor_fbdi_submission_batch(
    connection: Any,
    submission_batch: Any,
    *,
    max_workers: int = 4,
    raise_on_error: bool = False,
    monitor_options: Mapping[str, Any] | None = None,
) -> FbdiMonitorBatchResult:
    """Monitor only successful items from a Patch 2.2 submission batch."""
    items = getattr(submission_batch, "items", None)
    if items is None:
        raise FbdiMonitorError("submission_batch must expose items from submit_fbdi_imports_parallel.")
    requests: list[FbdiMonitorRequest] = []
    for item in items:
        if not bool(getattr(item, "success", False)):
            continue
        submission = getattr(item, "result", None)
        request_id = getattr(submission, "request_id", None)
        operation_id = getattr(submission, "operation_id", None)
        requests.append(FbdiMonitorRequest(
            request_id=_required_request_id(request_id),
            operation_id=operation_id,
            monitor_options=monitor_options,
        ))
    if not requests:
        raise FbdiMonitorError("The submission batch contains no successful request IDs to monitor.")
    return monitor_fbdi_imports_parallel(
        connection, requests, max_workers=max_workers, raise_on_error=raise_on_error,
    )


def _connection_monitor_fbdi_import(self: Any, request_id, **kwargs):
    return monitor_fbdi_import(self, request_id, **kwargs)


def _connection_monitor_fbdi_imports_parallel(self: Any, requests_to_monitor, **kwargs):
    return monitor_fbdi_imports_parallel(self, requests_to_monitor, **kwargs)


def _connection_monitor_fbdi_submission_batch(self: Any, submission_batch, **kwargs):
    return monitor_fbdi_submission_batch(self, submission_batch, **kwargs)


def install_fbdi_monitor_methods(connection_class: type) -> type:
    connection_class.monitor_fbdi_import = _connection_monitor_fbdi_import
    connection_class.monitor_fbdi_imports_parallel = _connection_monitor_fbdi_imports_parallel
    connection_class.monitor_fbdi_submission_batch = _connection_monitor_fbdi_submission_batch
    return connection_class


__all__ = [
    "FbdiMonitorError", "FbdiMonitorRequest", "FbdiMonitorItemResult",
    "FbdiMonitorBatchResult", "monitor_fbdi_import",
    "monitor_fbdi_imports_parallel", "monitor_fbdi_submission_batch",
    "install_fbdi_monitor_methods",
]