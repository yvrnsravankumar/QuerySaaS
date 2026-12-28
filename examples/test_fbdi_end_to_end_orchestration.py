import json
import threading
import zipfile
from pathlib import Path

import pytest

from querysaas.fbdi_orchestration import (
    FbdiOrchestrationError,
    FbdiWorkflowRequest,
    run_fbdi_workflow,
    run_fbdi_workflows_parallel,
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
        self.calls = []
    def post(self, url, **kwargs):
        with self.lock:
            self.calls.append(kwargs["json"])
            request_id = str(1000 + len(self.calls))
        return Response(request_id)


class Connection:
    url = "https://example.oraclecloud.com"
    auth_header = "Basic REDACTED"
    timeout = 30
    verify_ssl = True
    def __init__(self):
        self.session = Session()
        self.monitored = []
    def execute_fusion_query(self, sql):
        return [{"EXTERNAL_VERSION": "11.13.26.04.0", "NAME": "26B"}]
    def monitor_ess_job(self, request_id, **options):
        self.monitored.append((request_id, options))
        return {"request_id": request_id, "status": "SUCCEEDED"}


def catalog(path: Path):
    value = {
        "process": {"name": "Generic", "release": "26B"},
        "files": [{
            "csv_file_name": "Required.csv", "interface_table": "TEST_INT",
            "columns": [{"interface_column": "A", "csv_position": 1, "csv_exported": True}],
            "sample_projection": {
                "status": "READY",
                "reasons": [],
                "rows": [{"source_workbook_row": 7, "values": ["X"]}],
                "row_audits": [{
                    "source_workbook_row": 7,
                    "populated_source_values": 1,
                    "projected_nonblank_values": 1,
                    "discarded_source_positions": [],
                    "collision_source_positions": [],
                    "value_preservation_percent": 100.0,
                    "lineage": [{
                        "physical_interface_column": "A",
                        "csv_position": 1,
                        "projected_value": "X",
                    }],
                }],
            },
        }],
    }
    path.write_text(json.dumps(value), encoding="utf-8")
    return str(path)


def csv_workflow(tmp_path, number):
    source = tmp_path / f"source_{number}.csv"
    source.write_text("comment\nheader\nVALUE\n", encoding="utf-8")
    return FbdiWorkflowRequest(
        catalog_path=catalog(tmp_path / f"catalog_{number}.json"),
        output_path=str(tmp_path / f"package_{number}.zip"),
        document_account="fin/test/import",
        job_name="job/path,JobName",
        parameter_list=[number],
        csv_inputs=[{"source_path": str(source), "target_csv_name": "Required.csv", "rows_to_skip": 2}],
        operation_id=f"workflow-operation-{number}",
    )


def test_single_end_to_end_can_return_after_submission(tmp_path):
    connection = Connection()
    result = run_fbdi_workflow(connection, csv_workflow(tmp_path, 1), wait_for_completion=False)
    assert result.release_name == "26B"
    assert result.submission.request_id == "1001"
    assert result.monitoring is None
    with zipfile.ZipFile(result.package.package_path) as archive:
        assert archive.namelist() == ["Required.csv"]
    assert connection.session.calls[0]["OperationName"] == "importBulkData"
    assert connection.session.calls[0]["JobOptions"] == "ExtractFileType=ALL"
    assert "InterfaceDetails" not in connection.session.calls[0]["JobOptions"]


def test_single_end_to_end_can_wait_for_completion(tmp_path):
    connection = Connection()
    result = run_fbdi_workflow(connection, csv_workflow(tmp_path, 1), wait_for_completion=True)
    assert result.monitoring.success is True
    assert result.monitoring.final_status == "SUCCEEDED"
    assert len(connection.monitored) == 1


def test_parallel_end_to_end_submits_and_monitors_all(tmp_path):
    connection = Connection()
    workflows = [csv_workflow(tmp_path, index) for index in range(3)]
    result = run_fbdi_workflows_parallel(
        connection, workflows, submit_workers=3, monitor_workers=3,
        wait_for_completion=True,
    )
    assert result.total == 3
    assert result.packaged == 3
    assert result.submitted == 3
    assert result.monitored == 3
    assert result.failed == 0
    assert len(connection.session.calls) == 3
    assert len(connection.monitored) == 3


def test_catalog_sample_mode_is_supported(tmp_path):
    connection = Connection()
    request = FbdiWorkflowRequest(
        catalog_path=catalog(tmp_path / "catalog.json"),
        output_path=str(tmp_path / "sample.zip"),
        document_account="fin/test/import",
        job_name="job/path,JobName",
        mode="CATALOG_SAMPLE",
        target_csv_names=["Required.csv"],
        operation_id="catalog-sample-operation",
    )
    result = run_fbdi_workflow(connection, request)
    assert result.submission.request_id == "1001"


def test_parallel_requires_unique_outputs(tmp_path):
    first = csv_workflow(tmp_path, 1)
    second = FbdiWorkflowRequest(**{**first.__dict__, "operation_id": "another-operation"})
    with pytest.raises(FbdiOrchestrationError, match="unique output_path"):
        run_fbdi_workflows_parallel(Connection(), [first, second])