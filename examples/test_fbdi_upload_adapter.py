import zipfile

import pytest
import requests

from querysaas.fbdi_upload import (
    DEFAULT_JOB_OPTIONS,
    FbdiImportError,
    FbdiImportOutcomeUncertainError,
    submit_fbdi_import,
)


class Response:
    ok = True
    status_code = 201
    text = '{"ReqstId":"98765","DocumentId":"12345"}'
    def json(self):
        return {"ReqstId": "98765", "DocumentId": "12345"}


class Session:
    def __init__(self, failure=None):
        self.calls = []
        self.failure = failure
    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.failure:
            raise self.failure
        return Response()


class Connection:
    url = "https://example.oraclecloud.com"
    auth_header = "Basic REDACTED"
    timeout = 30
    verify_ssl = True
    def __init__(self, failure=None):
        self.session = Session(failure)


def package(tmp_path):
    path = tmp_path / "sample.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("OracleRequired.csv", "1,2,END\r\n")
    return path


def test_one_import_bulk_data_call_carries_job_details(tmp_path):
    connection = Connection()
    result = submit_fbdi_import(
        connection,
        package(tmp_path),
        "fin/generalLedger/import",
        "oracle/apps/ess/financials/generalLedger/programs/common,JournalImportLauncher",
        ["#NULL", "Ledger", None],
        operation_id="operation-123",
        validate_data="N",
        fusion_release="26B",
    )
    assert result.request_id == "98765"
    assert result.document_id == "12345"
    assert result.validation_flag == "N"
    assert len(connection.session.calls) == 1
    _, kwargs = connection.session.calls[0]
    payload = kwargs["json"]
    assert payload["OperationName"] == "importBulkData"
    assert payload["DocumentAccount"] == "fin/generalLedger/import"
    assert payload["JobName"].endswith(",JournalImportLauncher")
    assert payload["ParameterList"] == "#NULL,Ledger,#NULL"
    assert payload["JobOptions"] == "ExtractFileType=ALL"
    assert "InterfaceDetails" not in payload["JobOptions"]


def test_same_operation_id_returns_cached_result_without_resubmission(tmp_path):
    connection = Connection()
    arguments = (connection, package(tmp_path), "fin/generalLedger/import", "job/path,JobName")
    first = submit_fbdi_import(*arguments, operation_id="operation-123")
    second = submit_fbdi_import(*arguments, operation_id="operation-123")
    assert first == second
    assert len(connection.session.calls) == 1


def test_uncertain_submission_is_never_automatically_retried(tmp_path):
    connection = Connection(requests.Timeout("unknown outcome"))
    with pytest.raises(FbdiImportOutcomeUncertainError) as caught:
        submit_fbdi_import(
            connection, package(tmp_path), "fin/generalLedger/import", "job/path,JobName",
            operation_id="operation-123",
        )
    assert caught.value.retry_safe is False
    assert len(connection.session.calls) == 1


def test_validation_y_remains_reserved(tmp_path):
    with pytest.raises(FbdiImportError, match="reserved"):
        submit_fbdi_import(
            Connection(), package(tmp_path), "fin/generalLedger/import", "job/path,JobName",
            validate_data="Y",
        )


def test_missing_job_name_is_rejected_before_network(tmp_path):
    connection = Connection()
    with pytest.raises(FbdiImportError, match="job_name is required"):
        submit_fbdi_import(connection, package(tmp_path), "fin/generalLedger/import", "")
    assert connection.session.calls == []


def test_zip_must_still_contain_csv_files_only(tmp_path):
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as archive:
        archive.writestr("manifest.json", "{}")
    connection = Connection()
    with pytest.raises(Exception, match="non-CSV"):
        submit_fbdi_import(connection, bad, "fin/generalLedger/import", "job/path,JobName")
    assert connection.session.calls == []

def test_request_id_minus_one_is_rejected(tmp_path):
    class RejectedResponse(Response):
        def json(self):
            return {"ReqstId": "-1", "OperationName": "importBulkData"}
    connection = Connection()
    connection.session.post = lambda *args, **kwargs: RejectedResponse()
    with pytest.raises(FbdiImportError, match="rejected the submission"):
        submit_fbdi_import(
            connection, package(tmp_path), "fin/generalLedger/import",
            "job/path,JobName", operation_id="operation-rejected",
        )


def test_semicolon_job_separator_is_normalized(tmp_path):
    connection = Connection()
    submit_fbdi_import(
        connection, package(tmp_path), "fin/generalLedger/import",
        "job/path;JobName", operation_id="operation-semicolon",
    )
    assert connection.session.calls[0][1]["json"]["JobName"] == "job/path,JobName"

def test_default_job_options_excludes_interface_details(tmp_path):
    connection = Connection()
    submit_fbdi_import(
        connection, package(tmp_path), "fin/generalLedger/import",
        "job/path,JobName", operation_id="operation-job-options-default",
    )
    payload = connection.session.calls[0][1]["json"]
    assert payload["JobOptions"] == "ExtractFileType=ALL"
    assert "InterfaceDetails" not in payload["JobOptions"]


def test_explicit_job_options_override_is_preserved(tmp_path):
    connection = Connection()
    submit_fbdi_import(
        connection, package(tmp_path), "fin/generalLedger/import",
        "job/path,JobName", operation_id="operation-job-options-override",
        job_options="ExtractFileType=ALL,PurgeOption=N",
    )
    assert connection.session.calls[0][1]["json"]["JobOptions"] == "ExtractFileType=ALL,PurgeOption=N"