"""The startup-recovery and orphaned-delivery tasks, called through their task objects.

The services behind them are tested on their own (``test_task_recovery_service.py``,
``test_broker_orphans_*.py``). Pinned here: the lock wrapper's skip, the summary each task
builds from its collaborators, and that a failure inside startup recovery is reported in the
summary rather than raised into the worker.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.core.enums import FileStatus
from app.tasks.jobs import recovery
from tests.unit.support._fake_task_lock import install_task_lock

pytestmark = pytest.mark.unit


@pytest.fixture
def startup(monkeypatch: pytest.MonkeyPatch):
    keys = install_task_lock(monkeypatch)
    monkeypatch.setattr(recovery, "session_scope", MagicMock())
    detection = MagicMock()
    service = MagicMock()
    monkeypatch.setattr(recovery, "task_detection_service", detection)
    monkeypatch.setattr(recovery, "task_recovery_service", service)
    monkeypatch.setattr(recovery, "tasks_by_ids", lambda db, ids: [])
    return SimpleNamespace(keys=keys, detection=detection, service=service)


def test_startup_recovery_skips_when_another_replica_holds_the_lock(monkeypatch):
    install_task_lock(monkeypatch, acquired=False)

    result = recovery.startup_recovery_task.run()

    assert result["skipped"] is True


def test_startup_recovery_retries_only_files_reset_to_pending(startup):
    pending = SimpleNamespace(id=1, status=FileStatus.PENDING)
    completed = SimpleNamespace(id=2, status=FileStatus.COMPLETED)
    processing = SimpleNamespace(id=3, status=FileStatus.PROCESSING)
    startup.detection.identify_abandoned_files.return_value = ([pending, completed, processing], [])
    startup.detection.identify_orphaned_tasks.return_value = ["t1", "t2"]
    startup.service.reset_abandoned_files.return_value = {"files_reset": 1, "files_completed": 1}
    startup.service.schedule_file_retry.return_value = True
    startup.service.recover_orphaned_tasks.return_value = 2

    summary = recovery.startup_recovery_task.run()

    startup.service.schedule_file_retry.assert_called_once_with(1)
    assert summary == {
        "abandoned_files_found": 3,
        "abandoned_files_reset": 1,
        "abandoned_files_completed": 1,
        "orphaned_tasks_found": 2,
        "orphaned_tasks_failed": 2,
        "files_retried": 1,
    }
    assert startup.keys == ["system_startup_recovery"]


def test_startup_recovery_reports_a_failure_instead_of_raising(startup):
    startup.detection.identify_abandoned_files.side_effect = RuntimeError("db gone")

    summary = recovery.startup_recovery_task.run()

    assert summary["error"] == "db gone"
    assert summary["files_retried"] == 0


def test_reclaim_skips_when_the_sweep_lock_is_held(monkeypatch):
    install_task_lock(monkeypatch, acquired=False)
    reaper = MagicMock()
    monkeypatch.setattr(
        "app.services.transcription.orphan_reaper.reclaim_orphaned_deliveries", reaper
    )

    assert recovery.reclaim_orphaned_deliveries_task.run()["skipped"] is True
    reaper.assert_not_called()


def test_reclaim_returns_the_reapers_summary_and_warns_only_when_it_acted(monkeypatch, caplog):
    keys = install_task_lock(monkeypatch)
    answers = iter([{"requeued": 0}, {"requeued": 2, "exhausted": 0}])
    monkeypatch.setattr(
        "app.services.transcription.orphan_reaper.reclaim_orphaned_deliveries",
        lambda: next(answers),
    )

    with caplog.at_level(logging.WARNING, logger=recovery.logger.name):
        assert recovery.reclaim_orphaned_deliveries_task.run() == {"requeued": 0}
        assert not caplog.records
        assert recovery.reclaim_orphaned_deliveries_task.run() == {"requeued": 2, "exhausted": 0}

    assert any("Orphaned-delivery sweep" in r.message for r in caplog.records)
    assert keys == ["system.reclaim_orphaned_deliveries"] * 2
