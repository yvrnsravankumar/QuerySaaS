import threading
import time
from types import SimpleNamespace

import pytest

from querysaas.fbdi_monitor import (
    FbdiMonitorError,
    FbdiMonitorRequest,
    monitor_fbdi_imports_parallel,
    monitor_fbdi_submission_batch,
)


class Connection:
    def __init__(self):
        self.lock = threading.Lock()
        self.active = 0
        self.peak = 0
        self.calls = []
    def monitor_ess_job(self, request_id, **options):
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
            self.calls.append((request_id, options))
        time.sleep(0.05)
        with self.lock: self.active -= 1
        if request_id == "1002":
            raise TimeoutError("monitor timeout")
        return {"request_id": request_id, "status": "SUCCEEDED"}


def test_multiple_request_ids_are_monitored_in_parallel():
    connection = Connection()
    result = monitor_fbdi_imports_parallel(
        connection,
        [
            FbdiMonitorRequest("1001", "operation-1", {"poll_interval": 1}),
            FbdiMonitorRequest("1002", "operation-2"),
            FbdiMonitorRequest("1003", "operation-3"),
        ],
        max_workers=3,
    )
    assert result.total == 3
    assert result.completed == 2
    assert result.failed == 1
    assert connection.peak >= 2
    assert connection.peak <= 3
    assert [item.request_id for item in result.items] == ["1001", "1002", "1003"]
    assert all(item.resubmitted is False for item in result.items)
    assert result.items[0].final_status == "SUCCEEDED"


def test_monitoring_failure_does_not_submit_or_retry():
    connection = Connection()
    result = monitor_fbdi_imports_parallel(connection, ["1002"], max_workers=1)
    assert result.failed == 1
    assert [call[0] for call in connection.calls] == ["1002"]
    assert result.items[0].resubmitted is False


def test_submission_batch_monitors_successful_items_only():
    connection = Connection()
    batch = SimpleNamespace(items=(
        SimpleNamespace(success=True, result=SimpleNamespace(request_id="1001", operation_id="operation-1")),
        SimpleNamespace(success=False, result=None),
        SimpleNamespace(success=True, result=SimpleNamespace(request_id="1003", operation_id="operation-3")),
    ))
    result = monitor_fbdi_submission_batch(connection, batch, max_workers=2)
    assert result.total == 2
    assert [item.request_id for item in result.items] == ["1001", "1003"]


def test_duplicate_request_ids_are_rejected():
    with pytest.raises(FbdiMonitorError, match="unique request_id"):
        monitor_fbdi_imports_parallel(Connection(), ["1001", "1001"])


def test_monitor_worker_limit_is_bounded():
    with pytest.raises(FbdiMonitorError, match="1 through 32"):
        monitor_fbdi_imports_parallel(Connection(), ["1001"], max_workers=33)