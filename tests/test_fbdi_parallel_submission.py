import threading
import time
import zipfile

import pytest
import requests

from querysaas.fbdi_upload import (
    FbdiImportError,
    FbdiImportRequest,
    submit_fbdi_imports_parallel,
)


class Response:
    ok = True
    status_code = 201
    text = "ok"
    def __init__(self, request_id): self.request_id = request_id
    def json(self): return {"ReqstId": self.request_id}


class Session:
    def __init__(self):
        self.lock = threading.Lock()
        self.active = 0
        self.peak = 0
        self.calls = []
    def post(self, url, **kwargs):
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
            self.calls.append(kwargs["json"])
            number = len(self.calls)
        time.sleep(0.05)
        with self.lock: self.active -= 1
        return Response(str(1000 + number))


class Connection:
    url = "https://example.oraclecloud.com"
    auth_header = "Basic REDACTED"
    timeout = 30
    verify_ssl = True
    def __init__(self): self.session = Session()


def make_package(tmp_path, number):
    path = tmp_path / f"package_{number}.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"File{number}.csv", f"{number},END\r\n")
    return str(path)


def test_multiple_import_bulk_data_jobs_run_in_parallel(tmp_path):
    connection = Connection()
    requests_to_submit = [
        FbdiImportRequest(
            package_path=make_package(tmp_path, index),
            document_account="fin/generalLedger/import",
            job_name="job/path,JobName",
            parameter_list=[index],
            operation_id=f"parallel-operation-{index}",
        )
        for index in range(4)
    ]
    result = submit_fbdi_imports_parallel(connection, requests_to_submit, max_workers=3)
    assert result.total == 4
    assert result.succeeded == 4
    assert result.failed == 0
    assert connection.session.peak >= 2
    assert connection.session.peak <= 3
    assert [item.index for item in result.items] == [0, 1, 2, 3]
    assert all(call["OperationName"] == "importBulkData" for call in connection.session.calls)


def test_parallel_failure_is_isolated_and_not_retried(tmp_path, monkeypatch):
    import querysaas.fbdi_upload as module
    original = module.submit_fbdi_import
    calls = []
    def fake(connection, package_path, document_account, job_name, parameter_list=None, **kwargs):
        calls.append(kwargs["operation_id"])
        if kwargs["operation_id"] == "parallel-operation-1":
            error = requests.Timeout("uncertain")
            error.retry_safe = False
            raise error
        return original(connection, package_path, document_account, job_name, parameter_list, **kwargs)
    monkeypatch.setattr(module, "submit_fbdi_import", fake)
    connection = Connection()
    requests_to_submit = [
        FbdiImportRequest(make_package(tmp_path, index), "fin/generalLedger/import", "job/path,JobName", operation_id=f"parallel-operation-{index}")
        for index in range(3)
    ]
    result = submit_fbdi_imports_parallel(connection, requests_to_submit, max_workers=3)
    assert result.succeeded == 2
    assert result.failed == 1
    assert result.items[1].retry_safe is False
    assert calls.count("parallel-operation-1") == 1


def test_parallel_requires_unique_operation_ids(tmp_path):
    request = FbdiImportRequest(make_package(tmp_path, 1), "fin/generalLedger/import", "job/path,JobName", operation_id="same-operation")
    with pytest.raises(FbdiImportError, match="unique operation_id"):
        submit_fbdi_imports_parallel(Connection(), [request, request], max_workers=2)


def test_parallel_worker_limit_is_bounded(tmp_path):
    request = FbdiImportRequest(make_package(tmp_path, 1), "fin/generalLedger/import", "job/path,JobName")
    with pytest.raises(FbdiImportError, match="1 through 32"):
        submit_fbdi_imports_parallel(Connection(), [request], max_workers=33)