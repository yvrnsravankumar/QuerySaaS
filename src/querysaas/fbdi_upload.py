"""Unified Oracle Fusion FBDI import submission.

One importBulkData request carries the validated CSV-only ZIP and the selected
import job details. Fusion coordinates the content upload, interface loading,
and configured import processing. QuerySaaS performs one submission attempt and
never automatically retries an uncertain outcome.
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

import requests

from .fbdi_package import FbdiPackageError, inspect_fbdi_package

ERP_INTEGRATIONS_PATH = "/fscmRestApi/resources/11.13.18.05/erpintegrations"
ERP_INTEGRATIONS_MEDIA_TYPE = "application/vnd.oracle.adf.resourceitem+json"
IMPORT_SUBMITTED = "IMPORT_SUBMITTED"
IMPORT_OUTCOME_UNCERTAIN = "IMPORT_OUTCOME_UNCERTAIN"
DEFAULT_CALLBACK_URL = "#NULL"
DEFAULT_NOTIFICATION_CODE = "10"
DEFAULT_JOB_OPTIONS = "ExtractFileType=ALL"


class FbdiImportError(FbdiPackageError):
    """Base error for a unified Fusion FBDI import submission."""


class FbdiImportOutcomeUncertainError(FbdiImportError):
    """Fusion may have accepted the import request but no response arrived."""

    def __init__(self, message: str, *, operation_id: str, package_sha256: str):
        super().__init__(message)
        self.operation_id = operation_id
        self.package_sha256 = package_sha256
        self.retry_safe = False


@dataclass(frozen=True)
class FbdiImportRequest:
    package_path: str
    document_account: str
    job_name: str
    parameter_list: str | Sequence[Any] | None = None
    operation_id: str | None = None
    validate_data: str | bool | None = "N"
    fusion_release: str | None = None
    callback_url: str = DEFAULT_CALLBACK_URL
    notification_code: str = DEFAULT_NOTIFICATION_CODE
    job_options: str = DEFAULT_JOB_OPTIONS
    timeout: float | None = None


@dataclass(frozen=True)
class FbdiImportBatchItemResult:
    index: int
    operation_id: str | None
    success: bool
    result: "FbdiImportSubmissionResult | None"
    error_type: str | None
    error_message: str | None
    retry_safe: bool | None


@dataclass(frozen=True)
class FbdiImportBatchResult:
    total: int
    succeeded: int
    failed: int
    max_workers: int
    items: tuple[FbdiImportBatchItemResult, ...]

@dataclass(frozen=True)
class FbdiImportSubmissionResult:
    status: str
    operation_id: str
    request_id: str
    document_id: str | None
    package_path: str
    package_name: str
    package_sha256: str
    package_size_bytes: int
    csv_members: tuple[str, ...]
    document_account: str
    job_name: str
    parameter_list: str
    job_options: str
    notification_code: str
    callback_url: str
    fusion_release: str | None
    validation_flag: str
    submitted_at: str
    endpoint: str


def _required_text(value: Any, field: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise FbdiImportError(f"{field} is required.")
    if any(character in text for character in "\r\n\0"):
        raise FbdiImportError(f"{field} contains invalid control characters.")
    return text


def _validation_flag(value: str | bool | None) -> str:
    if value is None:
        return "N"
    if isinstance(value, bool):
        value = "Y" if value else "N"
    flag = str(value).strip().upper()
    if flag not in {"Y", "N"}:
        raise FbdiImportError("validate_data must be 'Y' or 'N'.")
    if flag == "Y":
        raise FbdiImportError(
            "validate_data='Y' is reserved; solution-schema and business-data validation is not implemented yet."
        )
    return flag


def _parameter_list(value: str | Sequence[Any] | None) -> str:
    if value is None:
        return "#NULL"
    if isinstance(value, str):
        text = value.strip()
        return text if text else "#NULL"
    if not isinstance(value, Sequence) or isinstance(value, (bytes, bytearray)):
        raise FbdiImportError("parameter_list must be CSV text or a sequence of parameter values.")
    return ",".join("#NULL" if item is None or str(item).strip() == "" else str(item).strip() for item in value)


def _base_url(connection: Any) -> str:
    for name in ("url", "base_url", "fusion_url"):
        value = getattr(connection, name, None)
        if value:
            return str(value).rstrip("/")
    raise FbdiImportError("FusionConnection has no base URL attribute.")


def _headers(connection: Any) -> dict[str, str]:
    headers = {"Accept": ERP_INTEGRATIONS_MEDIA_TYPE, "Content-Type": ERP_INTEGRATIONS_MEDIA_TYPE}
    auth = getattr(connection, "auth_header", None)
    if auth:
        headers["Authorization"] = str(auth)
    return headers


def _sender(connection: Any):
    for name in ("session", "_session"):
        post = getattr(getattr(connection, name, None), "post", None)
        if callable(post):
            return post
    return requests.post


def _safe_preview(response: Any, limit: int = 800) -> str:
    text = str(getattr(response, "text", "") or "")
    text = re.sub(r'(?i)("DocumentContent"\s*:\s*")[^"]+', r'\1[REDACTED]', text)
    return text[:limit]


def _response_json(response: Any) -> Mapping[str, Any]:
    try:
        value = response.json()
    except Exception as exc:
        raise FbdiImportError(f"Fusion importBulkData returned invalid JSON: {_safe_preview(response)}") from exc
    if not isinstance(value, Mapping):
        raise FbdiImportError("Fusion importBulkData response JSON is not an object.")
    return value


def _first_value(value: Mapping[str, Any], names: Sequence[str]) -> str | None:
    for name in names:
        candidate = value.get(name)
        if candidate not in (None, "", "#NULL"):
            return str(candidate).strip()
    items = value.get("items")
    if isinstance(items, list) and len(items) == 1 and isinstance(items[0], Mapping):
        return _first_value(items[0], names)
    return None


def _request_id(value: Mapping[str, Any]) -> str:
    request = _first_value(value, (
        "ReqstId", "RequestId", "RequestID", "requestId", "requestID",
        "ESSRequestId", "EssRequestId", "essRequestId", "result", "Result",
    ))
    if not request:
        raise FbdiImportError(
            "Fusion importBulkData response did not contain a request identifier. "
            f"Oracle response: {dict(value)!r}"
        )
    try:
        numeric_request = int(str(request).strip())
    except (TypeError, ValueError) as exc:
        raise FbdiImportError(
            f"Fusion importBulkData returned a nonnumeric request identifier {request!r}. "
            f"Oracle response: {dict(value)!r}"
        ) from exc
    if numeric_request <= 0:
        raise FbdiImportError(
            f"Fusion importBulkData rejected the submission with request identifier {numeric_request}. "
            f"Oracle response: {dict(value)!r}"
        )
    return str(numeric_request)


def submit_fbdi_import(
    connection: Any,
    package_path: str | os.PathLike[str],
    document_account: str,
    job_name: str,
    parameter_list: str | Sequence[Any] | None = None,
    *,
    operation_id: str | None = None,
    validate_data: str | bool | None = "N",
    fusion_release: str | None = None,
    callback_url: str = DEFAULT_CALLBACK_URL,
    notification_code: str = DEFAULT_NOTIFICATION_CODE,
    job_options: str = DEFAULT_JOB_OPTIONS,
    timeout: float | None = None,
) -> FbdiImportSubmissionResult:
    """Submit one metadata-driven importBulkData request."""
    validation = _validation_flag(validate_data)
    account = _required_text(document_account, "document_account")
    job = _required_text(job_name, "job_name")
    if ";" in job and "," not in job:
        if job.count(";") != 1:
            raise FbdiImportError("job_name contains multiple semicolon separators and cannot be normalized safely.")
        job = job.replace(";", ",", 1)
    if job.count(",") != 1:
        raise FbdiImportError("job_name must use the Oracle REST package,job format.")
    parameters = _parameter_list(parameter_list)
    options = _required_text(job_options, "job_options")
    callback = _required_text(callback_url, "callback_url")
    notification = _required_text(notification_code, "notification_code")
    package = Path(package_path).expanduser().resolve()
    inspection = inspect_fbdi_package(package)
    content = package.read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    request_operation_id = str(operation_id or uuid.uuid4())
    if not re.fullmatch(r"[A-Za-z0-9._:-]{8,128}", request_operation_id):
        raise FbdiImportError("operation_id must contain 8-128 safe identifier characters.")

    completed = getattr(connection, "_querysaas_fbdi_import_submissions", None)
    if completed is None:
        completed = {}
        setattr(connection, "_querysaas_fbdi_import_submissions", completed)
    if request_operation_id in completed:
        previous = completed[request_operation_id]
        if previous.package_sha256 != digest:
            raise FbdiImportError("operation_id was already used for a different package SHA-256.")
        return previous

    endpoint = _base_url(connection) + ERP_INTEGRATIONS_PATH
    payload = {
        "OperationName": "importBulkData",
        "DocumentContent": base64.b64encode(content).decode("ascii"),
        "ContentType": "zip",
        "FileName": package.name,
        "DocumentAccount": account,
        "JobName": job,
        "ParameterList": parameters,
        "CallbackURL": callback,
        "NotificationCode": notification,
        "JobOptions": options,
    }
    request_timeout = float(timeout if timeout is not None else getattr(connection, "timeout", 120))
    verify_ssl = bool(getattr(connection, "verify_ssl", True))
    try:
        response = _sender(connection)(
            endpoint,
            headers=_headers(connection),
            json=payload,
            timeout=request_timeout,
            verify=verify_ssl,
        )
    except (requests.Timeout, requests.ConnectionError) as exc:
        raise FbdiImportOutcomeUncertainError(
            "Fusion importBulkData transport failed after request dispatch. The import may already be running; do not resubmit automatically.",
            operation_id=request_operation_id,
            package_sha256=digest,
        ) from exc
    if getattr(response, "status_code", 0) in {401, 403}:
        raise FbdiImportError(f"Fusion importBulkData authorization failed with HTTP {response.status_code}.")
    if not bool(getattr(response, "ok", False)):
        raise FbdiImportError(
            f"Fusion importBulkData failed with HTTP {getattr(response, 'status_code', 'unknown')}: {_safe_preview(response)}"
        )
    response_value = _response_json(response)
    result = FbdiImportSubmissionResult(
        status=IMPORT_SUBMITTED,
        operation_id=request_operation_id,
        request_id=_request_id(response_value),
        document_id=_first_value(response_value, ("DocumentId", "DocumentID", "documentId", "ContentId", "ContentID")),
        package_path=str(package),
        package_name=package.name,
        package_sha256=digest,
        package_size_bytes=len(content),
        csv_members=tuple(inspection["members"]),
        document_account=account,
        job_name=job,
        parameter_list=parameters,
        job_options=options,
        notification_code=notification,
        callback_url=callback,
        fusion_release=fusion_release,
        validation_flag=validation,
        submitted_at=datetime.now(timezone.utc).isoformat(),
        endpoint=endpoint,
    )
    completed[request_operation_id] = result
    return result


def _coerce_import_request(value: FbdiImportRequest | Mapping[str, Any]) -> FbdiImportRequest:
    if isinstance(value, FbdiImportRequest):
        return value
    if isinstance(value, Mapping):
        return FbdiImportRequest(**dict(value))
    raise FbdiImportError("Each parallel submission item must be FbdiImportRequest or a mapping.")


def submit_fbdi_imports_parallel(
    connection: Any,
    requests_to_submit: Sequence[FbdiImportRequest | Mapping[str, Any]],
    *,
    max_workers: int = 4,
    raise_on_error: bool = False,
) -> FbdiImportBatchResult:
    """Submit independent importBulkData jobs concurrently with bounded workers.

    Every item remains one complete importBulkData request. Results are returned
    in input order. Failed or uncertain items are recorded independently and are
    never retried automatically.
    """
    if isinstance(max_workers, bool) or not isinstance(max_workers, int) or max_workers < 1 or max_workers > 32:
        raise FbdiImportError("max_workers must be an integer from 1 through 32.")
    if not isinstance(raise_on_error, bool):
        raise FbdiImportError("raise_on_error must be True or False.")
    items = [_coerce_import_request(value) for value in requests_to_submit]
    if not items:
        raise FbdiImportError("At least one FBDI import request is required.")
    operation_ids = [item.operation_id for item in items if item.operation_id]
    if len(operation_ids) != len(set(operation_ids)):
        raise FbdiImportError("Parallel FBDI requests must use unique operation_id values.")

    def submit(index: int, item: FbdiImportRequest):
        result = submit_fbdi_import(
            connection,
            item.package_path,
            item.document_account,
            item.job_name,
            item.parameter_list,
            operation_id=item.operation_id,
            validate_data=item.validate_data,
            fusion_release=item.fusion_release,
            callback_url=item.callback_url,
            notification_code=item.notification_code,
            job_options=item.job_options,
            timeout=item.timeout,
        )
        return index, result

    ordered: list[FbdiImportBatchItemResult | None] = [None] * len(items)
    with ThreadPoolExecutor(max_workers=min(max_workers, len(items)), thread_name_prefix="querysaas-fbdi") as executor:
        futures = {executor.submit(submit, index, item): (index, item) for index, item in enumerate(items)}
        for future in as_completed(futures):
            index, item = futures[future]
            try:
                _, result = future.result()
                ordered[index] = FbdiImportBatchItemResult(
                    index=index, operation_id=result.operation_id, success=True,
                    result=result, error_type=None, error_message=None, retry_safe=None,
                )
            except Exception as exc:
                ordered[index] = FbdiImportBatchItemResult(
                    index=index, operation_id=item.operation_id, success=False, result=None,
                    error_type=type(exc).__name__, error_message=str(exc),
                    retry_safe=getattr(exc, "retry_safe", None),
                )
    completed = tuple(item for item in ordered if item is not None)
    failed = sum(not item.success for item in completed)
    batch = FbdiImportBatchResult(
        total=len(completed), succeeded=len(completed) - failed, failed=failed,
        max_workers=min(max_workers, len(items)), items=completed,
    )
    if raise_on_error and failed:
        first = next(item for item in completed if not item.success)
        raise FbdiImportError(
            f"Parallel FBDI submission completed with {failed} failure(s); "
            f"first failure at index {first.index}: {first.error_type}: {first.error_message}"
        )
    return batch


def _connection_submit_fbdi_imports_parallel(self: Any, requests_to_submit, **kwargs):
    return submit_fbdi_imports_parallel(self, requests_to_submit, **kwargs)

def _connection_submit_fbdi_import(self: Any, package_path, document_account, job_name, parameter_list=None, **kwargs):
    return submit_fbdi_import(self, package_path, document_account, job_name, parameter_list, **kwargs)


def install_fbdi_import_methods(connection_class: type) -> type:
    connection_class.submit_fbdi_import = _connection_submit_fbdi_import
    connection_class.submit_fbdi_imports_parallel = _connection_submit_fbdi_imports_parallel
    if hasattr(connection_class, "upload_fbdi_package"):
        delattr(connection_class, "upload_fbdi_package")
    return connection_class


__all__ = [
    "ERP_INTEGRATIONS_PATH", "ERP_INTEGRATIONS_MEDIA_TYPE", "IMPORT_SUBMITTED",
    "IMPORT_OUTCOME_UNCERTAIN", "DEFAULT_CALLBACK_URL", "DEFAULT_NOTIFICATION_CODE",
    "DEFAULT_JOB_OPTIONS", "FbdiImportError", "FbdiImportOutcomeUncertainError",
    "FbdiImportRequest", "FbdiImportBatchItemResult", "FbdiImportBatchResult",
    "FbdiImportSubmissionResult", "submit_fbdi_import", "submit_fbdi_imports_parallel",
    "install_fbdi_import_methods",
]