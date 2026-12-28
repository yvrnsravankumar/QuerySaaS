"""Oracle Fusion HCM Data Loader client using the shared Fusion transport."""
from __future__ import annotations
import base64, time
from dataclasses import dataclass
from pathlib import Path
from .fusion_transport import (
    FusionTransportError,
    FusionTransportAuthenticationError,
    FusionTransportAuthorizationError,
    FusionTransportTimeoutError,
)

RESOURCE = "/hcmRestApi/resources/11.13.18.05/dataLoadDataSets"
ACTION_MEDIA = "application/vnd.oracle.adf.action+json"
class HdlApiError(FusionTransportError): pass
class HdlAuthenticationError(FusionTransportAuthenticationError): pass
class HdlAuthorizationError(FusionTransportAuthorizationError): pass
class HdlTimeoutError(FusionTransportTimeoutError): pass

@dataclass(frozen=True)
class HdlSubmissionResult:
    content_id: str
    request_id: str
    data_set_name: str
    upload_response: dict
    submission_response: dict

def _value(doc, *names):
    if isinstance(doc, dict):
        folded = {str(k).casefold(): v for k, v in doc.items()}
        for name in names:
            value = folded.get(name.casefold())
            if value not in (None, ""):
                if isinstance(value, (str, int, float)): return str(value)
                nested = _value(value, *names)
                if nested: return nested
        for value in doc.values():
            found = _value(value, *names)
            if found: return found
    elif isinstance(doc, list):
        for value in doc:
            found = _value(value, *names)
            if found: return found
    return None

def _post(connection, action, payload, operation):
    return connection.call_rest_api("POST", f"{RESOURCE}/action/{action}",
        json_body=payload, content_type=ACTION_MEDIA,
        headers={"REST-Framework-Version": "4"}, response_type="json",
        operation_name=operation).data

def upload_hdl_file(connection, package_path, *, content_id=None, file_encryption="NONE"):
    path = Path(package_path).expanduser().resolve()
    if not path.is_file(): raise HdlApiError(f"HDL package not found: {path}")
    payload = {"fileName": path.name, "content": base64.b64encode(path.read_bytes()).decode("ascii"),
               "fileEncryption": file_encryption}
    if content_id: payload["contentId"] = content_id
    document = _post(connection, "uploadFile", payload, "HDL uploadFile")
    identifier = _value(document, "contentId", "content_id", "dDocName")
    if not identifier and isinstance(document.get("result") if isinstance(document, dict) else None, str):
        identifier = str(document["result"])
    if not identifier: raise HdlApiError("HDL upload succeeded but no content ID was returned.")
    return identifier, document

def create_hdl_data_set(connection, content_id, data_set_name, *, delete_source_file_flag="N",
                        file_encryption="NONE", import_threads=None, load_threads=None,
                        import_max_error_percentage=None, load_max_error_percentage=None):
    payload = {"contentId": content_id, "dataSetName": data_set_name,
               "fileAction": "IMPORT_AND_LOAD", "deleteSourceFileFlag": delete_source_file_flag,
               "fileEncryption": file_encryption}
    optional = {"importConcurrentThreads": import_threads, "loadConcurrentThreads": load_threads,
                "importMaxErrorPercentage": import_max_error_percentage,
                "loadMaxErrorPercentage": load_max_error_percentage}
    payload.update({k: v for k, v in optional.items() if v is not None})
    document = _post(connection, "createFileDataSet", payload, "HDL createFileDataSet")
    request_id = _value(document, "RequestId", "requestId", "request_id")
    if not request_id and isinstance(document.get("result") if isinstance(document, dict) else None, (str, int)):
        request_id = str(document["result"])
    if not request_id: raise HdlApiError("HDL submission succeeded but no request ID was returned.")
    return request_id, document

def _get(connection, path, operation):
    return connection.call_rest_api("GET", path, headers={"REST-Framework-Version": "4"},
        response_type="json", operation_name=operation).data

def get_hdl_data_set(connection, request_id): return _get(connection, f"{RESOURCE}/{request_id}", "HDL get data set")
def get_hdl_business_objects(connection, request_id): return _get(connection, f"{RESOURCE}/{request_id}/child/dataSetBusinessObjects", "HDL get business objects")
def get_hdl_messages(connection, request_id): return _get(connection, f"{RESOURCE}/{request_id}/child/messages", "HDL get messages")
def get_hdl_processes(connection, request_id): return _get(connection, f"{RESOURCE}/{request_id}/child/submittedProcesses", "HDL get processes")

def _status(document):
    return (_value(document, "Status", "DataSetStatus", "ProcessStatus") or "UNKNOWN").upper().replace(" ", "_")

def monitor_hdl_data_set(connection, request_id, *, poll_interval=15, timeout=7200, on_poll=None):
    deadline = time.monotonic() + timeout; history = []
    good = {"COMPLETED", "COMPLETE", "SUCCESS", "SUCCEEDED", "LOADED", "LOAD_COMPLETE"}
    bad = {"ERROR", "FAILED", "CANCELLED", "CANCELED", "STOPPED", "ROLLBACK_COMPLETE", "ROLLED_BACK"}
    while True:
        document = get_hdl_data_set(connection, request_id); state = _status(document)
        history.append({"status": state, "response": document})
        if on_poll: on_poll(state, document)
        if state in good: return {"success": True, "final_status": state, "history": history, "response": document}
        if state in bad: return {"success": False, "final_status": state, "history": history, "response": document}
        if time.monotonic() >= deadline: raise HdlTimeoutError(f"HDL data set {request_id} did not finish within {timeout} seconds.")
        time.sleep(poll_interval)

def install_hdl_api_methods(cls):
    cls.upload_hdl_file = upload_hdl_file; cls.create_hdl_data_set = create_hdl_data_set
    cls.get_hdl_data_set = get_hdl_data_set; cls.get_hdl_business_objects = get_hdl_business_objects
    cls.get_hdl_messages = get_hdl_messages; cls.get_hdl_processes = get_hdl_processes
    cls.monitor_hdl_data_set = monitor_hdl_data_set
    return cls
