"""Regression tests for the FBDI upload payload (added 2026-12-23).

They protect the three things that were wrong in fbdi_upload.py:
  1. the default JobOptions carried the literal placeholder InterfaceDetails=TO_DETERMINE (twice);
  2. a payload expression silently replaced an empty or 'ExtractFileType=ALL' value with the placeholder;
  3. JobName was built from the raw job_name (leading slash added, ';' left in) instead of the validated, normalized job name.
Nothing here talks to Fusion: a fake connection records the request.
"""
import zipfile

import pytest

from querysaas import fbdi_upload
from querysaas.fbdi_upload import FbdiImportError, submit_fbdi_import


class _Response:
    ok = True
    status_code = 201
    text = "{}"

    def json(self):
        return {"ReqstId": "123456", "OperationName": "importBulkData"}


class _Session:
    def __init__(self):
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return _Response()


class _Connection:
    url = "https://fusion.example.com"
    auth_header = "Basic dGVzdDp0ZXN0"
    timeout = 30
    verify_ssl = True

    def __init__(self):
        self.session = _Session()


def _package(tmp_path):
    path = tmp_path / "package.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("Required.csv", "a,b\n1,2\n")
    return path


def _sent(tmp_path, job_name="job/path,JobName", **kwargs):
    connection = _Connection()
    submit_fbdi_import(connection, _package(tmp_path), "fin/test/import", job_name, **kwargs)
    return connection.session.calls[0][1]["json"]


def test_the_default_constant_has_no_placeholder():
    assert fbdi_upload.DEFAULT_JOB_OPTIONS == "ExtractFileType=ALL"
    assert "TO_DETERMINE" not in fbdi_upload.DEFAULT_JOB_OPTIONS


def test_no_placeholder_text_exists_anywhere_in_the_module_source():
    source = open(fbdi_upload.__file__, encoding="utf-8").read()
    assert "TO_DETERMINE" not in source


def test_job_options_are_sent_exactly_as_validated(tmp_path):
    assert _sent(tmp_path)["JobOptions"] == "ExtractFileType=ALL"
    assert _sent(tmp_path, job_options="ExtractFileType=ALL")["JobOptions"] == "ExtractFileType=ALL"
    assert _sent(tmp_path, job_options="  ExtractFileType=ALL,InterfaceDetails=7  ")["JobOptions"] == "ExtractFileType=ALL,InterfaceDetails=7"
    assert _sent(tmp_path, job_options="ExtractFileType=ALL,PurgeOption=N")["JobOptions"] == "ExtractFileType=ALL,PurgeOption=N"


def test_an_empty_job_options_value_is_rejected_not_replaced(tmp_path):
    for empty in ("", "   ", None):
        with pytest.raises(FbdiImportError, match="job_options is required"):
            _sent(tmp_path, job_options=empty)


def test_the_job_name_is_sent_normalized_and_unchanged(tmp_path):
    assert _sent(tmp_path, "job/path,JobName")["JobName"] == "job/path,JobName"
    assert _sent(tmp_path, "job/path;JobName")["JobName"] == "job/path,JobName"
    assert _sent(tmp_path, "  job/path;JobName  ")["JobName"] == "job/path,JobName"


def test_a_leading_slash_from_the_catalog_is_kept_and_none_is_invented(tmp_path):
    catalog = "/oracle/apps/ess/financials/generalLedger/programs/common,JournalImportLauncher"
    assert _sent(tmp_path, catalog)["JobName"] == catalog
    assert _sent(tmp_path, catalog.lstrip("/"))["JobName"] == catalog.lstrip("/")


def test_the_job_name_must_still_have_exactly_one_separator(tmp_path):
    for bad in ("nopair", "a,b,c", "a;b;c"):
        with pytest.raises(FbdiImportError):
            _sent(tmp_path, bad)


def test_the_payload_has_no_placeholder_for_any_default_call(tmp_path):
    payload = _sent(tmp_path)
    assert all("TO_DETERMINE" not in str(value) for key, value in payload.items() if key != "DocumentContent")
