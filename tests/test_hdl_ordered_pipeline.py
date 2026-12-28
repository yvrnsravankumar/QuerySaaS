from __future__ import annotations

import json
from pathlib import Path

import pytest

from querysaas.hdl_orchestration import HdlPipelineError, run_hdl_pipeline


WORKER_TEXT = (
    "METADATA|Worker|PersonNumber|StartDate\n"
    "MERGE|Worker|100|2026/01/01\n"
)


class SimulatedFusionConnection:
    def __init__(self, failed_request_id=None):
        self.failed_request_id = failed_request_id
        self.upload_calls = []
        self.submit_calls = []
        self.monitor_calls = []
        self.business_object_calls = []
        self.message_calls = []
        self.process_calls = []

    def upload_hdl_file(self, package_path):
        package_path = Path(package_path)
        assert package_path.is_file()
        content_id = f"CONTENT-{len(self.upload_calls) + 1}"
        self.upload_calls.append({
            "package_path": str(package_path),
            "content_id": content_id,
        })
        return content_id, {
            "result": {"contentId": content_id},
            "simulated": True,
        }

    def create_hdl_data_set(self, content_id, data_set_name):
        request_id = f"REQUEST-{len(self.submit_calls) + 1}"
        self.submit_calls.append({
            "content_id": content_id,
            "data_set_name": data_set_name,
            "request_id": request_id,
            "file_action": "IMPORT_AND_LOAD",
        })
        return request_id, {
            "result": {"RequestId": request_id},
            "fileAction": "IMPORT_AND_LOAD",
            "simulated": True,
        }

    def monitor_hdl_data_set(self, request_id, **kwargs):
        self.monitor_calls.append(request_id)
        failed = request_id == self.failed_request_id
        state = "FAILED" if failed else "SUCCESS"
        callback = kwargs.get("on_poll")
        if callback:
            callback(state, {"RequestId": request_id, "Status": state})
        return {
            "success": not failed,
            "final_status": state,
            "history": [{"status": state}],
            "response": {"RequestId": request_id, "Status": state},
        }

    def get_hdl_business_objects(self, request_id):
        self.business_object_calls.append(request_id)
        return {"items": [{"RequestId": request_id, "BusinessObject": "Worker"}]}

    def get_hdl_messages(self, request_id):
        self.message_calls.append(request_id)
        return {"items": [{"RequestId": request_id, "Message": "Simulated status"}]}

    def get_hdl_processes(self, request_id):
        self.process_calls.append(request_id)
        return {"items": [{"RequestId": request_id, "Process": "Import and Load"}]}


def create_steps(tmp_path):
    names = [
        ("Employee Creation", "01_employee_creation.dat"),
        ("Manager Assignment", "02_manager_assignment.dat"),
        ("Employee Termination", "03_employee_termination.dat"),
    ]
    steps = []
    for index, (name, file_name) in enumerate(names, 1):
        source = tmp_path / file_name
        source.write_text(
            WORKER_TEXT.replace("|100|", f"|10{index}|") ,
            encoding="utf-8",
        )
        steps.append({
            "name": name,
            "input_file": str(source),
            "object_name": "Worker",
        })
    return steps


def test_three_step_pipeline_executes_strictly_in_order(tmp_path):
    connection = SimulatedFusionConnection()
    events = []

    result = run_hdl_pipeline(
        connection,
        create_steps(tmp_path),
        pipeline_name="Ordered Employee Lifecycle",
        run_root=tmp_path / "runs",
        poll_interval=0.01,
        timeout_per_step=10,
        on_event=lambda index, name, status, request_id: events.append(
            (index, name, status, request_id)
        ),
    )

    assert result.status == "SUCCESS"
    assert [step.name for step in result.steps] == [
        "Employee Creation",
        "Manager Assignment",
        "Employee Termination",
    ]
    assert [step.status for step in result.steps] == ["SUCCESS"] * 3
    assert [call["content_id"] for call in connection.upload_calls] == [
        "CONTENT-1", "CONTENT-2", "CONTENT-3"
    ]
    assert [call["request_id"] for call in connection.submit_calls] == [
        "REQUEST-1", "REQUEST-2", "REQUEST-3"
    ]
    assert connection.monitor_calls == ["REQUEST-1", "REQUEST-2", "REQUEST-3"]

    run_directory = Path(result.run_directory)
    pipeline_result = json.loads((run_directory / "pipeline_result.json").read_text(encoding="utf-8"))
    assert pipeline_result["status"] == "SUCCESS"
    assert len(pipeline_result["steps"]) == 3

    for index, directory_name in enumerate([
        "01_Employee_Creation",
        "02_Manager_Assignment",
        "03_Employee_Termination",
    ], 1):
        step_directory = run_directory / directory_name
        assert (step_directory / "staging" / "Worker.dat").is_file()
        assert (step_directory / f"{index:02d}_{directory_name[3:]}.zip").is_file()
        assert (step_directory / "backup").is_dir()
        assert (step_directory / "package_audit.json").is_file()
        assert (step_directory / "upload_response.json").is_file()
        assert (step_directory / "submission_response.json").is_file()
        assert (step_directory / "monitoring.json").is_file()
        assert (step_directory / "business_objects.json").is_file()
        assert (step_directory / "messages.json").is_file()
        assert (step_directory / "processes.json").is_file()
        assert (step_directory / "result.json").is_file()

    packaging_events = [event for event in events if event[2] == "PACKAGING"]
    assert [event[0] for event in packaging_events] == [1, 2, 3]


def test_pipeline_stops_after_second_step_failure(tmp_path):
    connection = SimulatedFusionConnection(failed_request_id="REQUEST-2")

    with pytest.raises(HdlPipelineError, match="stopped at step 2"):
        run_hdl_pipeline(
            connection,
            create_steps(tmp_path),
            pipeline_name="Stop on Manager Failure",
            run_root=tmp_path / "runs",
            poll_interval=0.01,
            timeout_per_step=10,
        )

    assert len(connection.upload_calls) == 2
    assert len(connection.submit_calls) == 2
    assert connection.monitor_calls == ["REQUEST-1", "REQUEST-2"]
    assert all("03_Employee_Termination" not in call["package_path"] for call in connection.upload_calls)

    pipeline_results = list((tmp_path / "runs").rglob("pipeline_result.json"))
    assert len(pipeline_results) == 1
    document = json.loads(pipeline_results[0].read_text(encoding="utf-8"))
    assert document["status"] == "FAILED"
    assert [step["status"] for step in document["steps"]] == ["SUCCESS", "FAILED"]
    assert len(document["steps"]) == 2


def test_each_step_uses_a_separate_worker_zip(tmp_path):
    connection = SimulatedFusionConnection()
    result = run_hdl_pipeline(
        connection,
        create_steps(tmp_path),
        pipeline_name="Separate Worker Packages",
        run_root=tmp_path / "runs",
        poll_interval=0.01,
        timeout_per_step=10,
    )

    package_paths = [Path(step.package_path) for step in result.steps]
    assert len({str(path) for path in package_paths}) == 3
    for package in package_paths:
        import zipfile
        with zipfile.ZipFile(package) as archive:
            assert archive.namelist() == ["Worker.dat"]
            assert archive.testzip() is None
