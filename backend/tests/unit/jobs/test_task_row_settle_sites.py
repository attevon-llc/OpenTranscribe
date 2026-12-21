"""Every sweep and handler that settles a task row it holds goes through ``settle_task_row``.

``settle_task_row`` is the task-row state machine's staged transition (issue #1402, D-007): it
refuses an active status (activation needs the run fence and the one-active-row check only
``update_task_status`` applies) and logs the transition. Each site below used to write
``task.status`` itself; each test drives the real site and asserts the machine recorded the
move, so a site that goes back to a bare assignment fails here as well as in the
``check_status_writes`` ratchet.
"""

from __future__ import annotations

import logging
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.task import Task
from app.services.jobs import task_status

pytestmark = pytest.mark.unit

MACHINE = task_status.__name__


def _row(task_id: str = "t-1", status: str = "in_progress", task_type: str = "summary") -> Task:
    return Task(id=task_id, status=status, task_type=task_type, media_file_id=None)


def _moves(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The transitions the state machine logged, as ``<id>:<old>-><new>``."""
    out = []
    for record in caplog.records:
        if record.name == MACHINE and "state change" in record.getMessage():
            task_id, _, rest = record.getMessage().removeprefix("Task ").partition(" ")
            old_new = rest.removeprefix("state change: ").replace(" -> ", "->")
            out.append(f"{task_id}:{old_new}")
    return out


@pytest.fixture
def machine_log(caplog: pytest.LogCaptureFixture) -> pytest.LogCaptureFixture:
    caplog.set_level(logging.DEBUG, logger=MACHINE)
    return caplog


# ---- the transition itself ------------------------------------------------------------------


@pytest.mark.parametrize("active", ["pending", "in_progress"])
def test_an_active_status_is_refused_and_the_row_is_untouched(active: str) -> None:
    row = _row(status="failed")
    with pytest.raises(ValueError, match="not a settled status"):
        task_status.settle_task_row(row, active)
    assert row.status == "failed"
    assert row.updated_at is None


def test_a_settled_move_stamps_completion_and_the_update_time() -> None:
    row = _row()
    task_status.settle_task_row(row, "failed", error_message="why")
    assert (row.status, row.error_message) == ("failed", "why")
    assert row.completed_at is not None
    assert row.updated_at is not None


def test_completed_false_leaves_the_completion_time_alone() -> None:
    row = _row()
    task_status.settle_task_row(row, "completed", progress=1.0, completed=False)
    assert (row.status, row.progress, row.completed_at) == ("completed", 1.0, None)


# ---- the sites ------------------------------------------------------------------------------


def test_cancel_without_a_cooperative_flag_settles_the_row(machine_log) -> None:
    from app.services.jobs import task_cancel

    row = _row()
    media_file = MediaFile(status=FileStatus.PROCESSING, is_quarantined=False)
    with patch.object(task_cancel.task_row_queries, "get_task", return_value=row):
        task_cancel._finalize_unconfirmed_cancellation(MagicMock(), media_file, "t-1")

    assert _moves(machine_log) == ["t-1:in_progress->failed"]
    assert row.error_message == "Task cancelled by user"


def test_a_confirmed_user_cancel_settles_the_row(machine_log) -> None:
    from app.services.transcription import cancelled_run_queries

    row = _row(task_type="transcription")
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = row
    cancelled_run_queries.mark_task_cancelled(db, "t-1")

    assert _moves(machine_log) == ["t-1:in_progress->failed"]
    assert row.error_message == cancelled_run_queries.CANCELLED_BY_USER
    assert row.completed_at is not None


def test_retiring_a_lost_run_settles_its_row(machine_log) -> None:
    from app.services.transcription import transcription_retry

    row = _row(task_type="transcription")
    with (
        patch.object(transcription_retry, "supersede_run"),
        patch.object(transcription_retry, "find_task", return_value=row),
    ):
        transcription_retry._retire_run(MagicMock(), "t-1", "file-uuid", "worker lost")

    assert _moves(machine_log) == ["t-1:in_progress->failed"]
    assert row.error_message == "worker lost"


def test_the_stuck_llm_sweep_settles_each_row(machine_log) -> None:
    from app.services.jobs.task_recovery_post_transcription import (
        TaskRecoveryPostTranscriptionMixin,
    )

    rows = [_row("a"), _row("b")]
    stats = TaskRecoveryPostTranscriptionMixin().recover_stuck_llm_tasks(MagicMock(), rows)

    assert stats["tasks_marked_failed"] == 2
    assert _moves(machine_log) == ["a:in_progress->failed", "b:in_progress->failed"]


def test_the_orphaned_task_sweep_settles_each_row(machine_log) -> None:
    from app.services.jobs.task_recovery_stuck import TaskRecoveryStuckMixin

    rows = [_row("a"), _row("b", status="pending")]
    assert TaskRecoveryStuckMixin().recover_orphaned_tasks(MagicMock(), rows) == 2
    assert _moves(machine_log) == ["a:in_progress->failed", "b:pending->failed"]
    assert {r.error_message for r in rows} == {"Task interrupted by system restart"}


def test_the_retriable_error_sweep_settles_the_old_rows(machine_log) -> None:
    from app.services.jobs import task_recovery_retry
    from app.services.jobs.task_recovery_retry import TaskRecoveryRetryMixin

    media_file = MediaFile(
        id=7, filename="f", error_category="network", retry_count=0, active_task_id="old"
    )
    stale = _row("old")
    service = TaskRecoveryRetryMixin()
    with (
        patch.object(
            task_recovery_retry.task_row_queries, "tasks_of_files", return_value={7: [stale]}
        ),
        patch.object(task_recovery_retry, "update_media_file_status"),
        patch.object(service, "schedule_file_retry_after_release", return_value=True),
    ):
        stats = service.recover_retriable_error_files(MagicMock(), [media_file])

    assert stats["files_retried"] == 1
    assert _moves(machine_log) == ["old:in_progress->failed"]
    assert stale.error_message == "Reset for automatic retry"


def test_startup_recovery_settles_the_stale_rows(machine_log, monkeypatch) -> None:
    from app.tasks.jobs import recovery
    from tests.unit.support._fake_task_lock import install_task_lock

    install_task_lock(monkeypatch)
    stale = _row("lost", task_type="summary")
    detection = MagicMock()
    detection.identify_abandoned_files.return_value = ([], ["lost"])
    detection.identify_orphaned_tasks.return_value = []
    service = MagicMock()
    service.reset_abandoned_files.return_value = {"files_reset": 0, "files_completed": 0}
    service.recover_orphaned_tasks.return_value = 0
    monkeypatch.setattr(recovery, "session_scope", MagicMock())
    monkeypatch.setattr(recovery, "task_detection_service", detection)
    monkeypatch.setattr(recovery, "task_recovery_service", service)
    monkeypatch.setattr(recovery, "tasks_by_ids", lambda db, ids: [stale])

    summary = recovery.startup_recovery_task.run()

    assert "error" not in summary
    assert _moves(machine_log) == ["lost:in_progress->failed"]
    assert stale.error_message == "Celery task lost after system restart"


def test_the_voiceprint_stage_completes_the_parent_run_through_the_machine(
    machine_log,
) -> None:
    from app.tasks.speakers import speaker_embedding_task

    parent = _row("run-1", task_type="transcription")
    with (
        patch(
            "app.services.transcription.pipeline_run_queries.open_transcription_task",
            return_value=parent,
        ),
        patch("app.tasks.transcription.postprocess._fire_completion_metering"),
        patch("app.tasks.diarization.rediarize_task._resolve_asr_provider", return_value="x"),
    ):
        speaker_embedding_task._complete_and_meter_parent(MagicMock(), 3, "stage-1", "run-1")

    assert _moves(machine_log) == ["run-1:in_progress->completed"]
    # Fields exactly as the direct write left them: progress 1.0, completion time untouched.
    assert (parent.progress, parent.completed_at) == (1.0, None)
