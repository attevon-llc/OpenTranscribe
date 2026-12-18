"""Every row selection that feeds a recovery loop is bounded, and the bound cannot starve it.

The recovery services write a file's status one row at a time (each file's recovery is
independent), so the bound belongs on the SELECT that feeds the loop: at most
``RECOVERY_SWEEP_BATCH_SIZE`` rows per pass, oldest first. A bound is only safe when the rows a
pass leaves untouched are not the ones it reads next time, so the selections whose rows can
stay put for good (files out of retries, PENDING files whose error is recoverable) filter them
in SQL. Real Postgres.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.task import Task
from app.services.jobs import task_detection_errors
from app.services.jobs import task_detection_stuck
from app.services.jobs.task_detection_service import TaskDetectionService
from app.utils.error_classification import ErrorCategory

pytestmark = pytest.mark.unit

OLD = datetime.now(UTC) - timedelta(days=2)


def _file(db, user, **fields: Any) -> MediaFile:
    values: dict[str, Any] = {
        "filename": f"f-{uuid.uuid4().hex[:8]}.wav",
        "storage_path": f"user_{user.id}/{uuid.uuid4().hex[:8]}.wav",
        "file_size": 1024,
        "content_type": "audio/wav",
        "upload_time": OLD,
        "task_last_update": OLD,
        "completed_at": OLD,
        **fields,
    }
    row = MediaFile(user_id=user.id, **values)
    db.add(row)
    db.flush()
    return row


@pytest.fixture
def batch_of_one(monkeypatch):
    """Shrink the sweep bound to one row in both detection modules."""
    monkeypatch.setattr(task_detection_errors, "RECOVERY_SWEEP_BATCH_SIZE", 1)
    monkeypatch.setattr(task_detection_stuck, "RECOVERY_SWEEP_BATCH_SIZE", 1)


def _two_downloading(db, user) -> list[MediaFile]:
    return [_file(db, user, status=FileStatus.DOWNLOADING) for _ in range(2)]


def _two_abandoned(db, user) -> list[MediaFile]:
    return [_file(db, user, status=FileStatus.PROCESSING) for _ in range(2)]


def _two_pending_unrecoverable(db, user) -> list[MediaFile]:
    return [
        _file(
            db,
            user,
            status=FileStatus.PENDING,
            file_size=0,
            storage_path="",
            last_error_message="This is a private video",
        )
        for _ in range(2)
    ]


def _two_problem_files(db, user) -> list[MediaFile]:
    return [_file(db, user, status=FileStatus.PENDING) for _ in range(2)]


def _two_oom(db, user) -> list[MediaFile]:
    return [
        _file(db, user, status=FileStatus.ERROR, error_category=ErrorCategory.GPU_OOM.value)
        for _ in range(2)
    ]


def _two_retriable(db, user) -> list[MediaFile]:
    return [
        _file(db, user, status=FileStatus.ERROR, error_category=ErrorCategory.NETWORK_ERROR.value)
        for _ in range(2)
    ]


_SELECTIONS: dict[str, tuple[Callable[..., list[MediaFile]], Callable[[Any], list[Any]]]] = {
    "stuck_downloading": (_two_downloading, lambda db: _stuck_downloading(db)),
    "abandoned": (
        _two_abandoned,
        lambda db: TaskDetectionService().identify_abandoned_files(db)[0],
    ),
    "stuck_pending_download": (
        _two_pending_unrecoverable,
        lambda db: TaskDetectionService().identify_stuck_pending_download_files(db),
    ),
    "user_problem_files": (
        _two_problem_files,
        lambda db: TaskDetectionService().find_user_problem_files(db, None),
    ),
    "oom": (_two_oom, lambda db: TaskDetectionService().identify_oom_error_files(db)),
    "retriable": (
        _two_retriable,
        lambda db: sum(
            TaskDetectionService().identify_retriable_error_files_split(
                db, youtube_batch_size=5, transcription_batch_size=5
            ),
            [],
        ),
    ),
}


def _stuck_downloading(db) -> list[MediaFile]:
    return TaskDetectionService().identify_stuck_downloading_files(db)


@pytest.mark.parametrize("name", sorted(_SELECTIONS))
def test_each_recovery_selection_reads_at_most_the_bound(
    db_session, normal_user, batch_of_one, monkeypatch, name
):
    from app.core import task_liveness

    # Every download lease reads DEAD, so each DOWNLOADING file is stuck.
    monkeypatch.setattr(
        task_liveness,
        "probe_runs",
        lambda run_ids: {r: SimpleNamespace(state=task_liveness.RunState.DEAD) for r in run_ids},
    )
    seed, select = _SELECTIONS[name]
    rows = seed(db_session, normal_user)

    picked = [f for f in select(db_session) if f.id in {r.id for r in rows}]

    assert [f.id for f in picked] == [rows[0].id], f"{name} did not read one row, oldest first"


def test_orphaned_task_selection_reads_at_most_the_bound(db_session, normal_user, batch_of_one):
    old = datetime.now(UTC) - timedelta(days=3)
    for i in range(2):
        media = _file(db_session, normal_user, status=FileStatus.PROCESSING)
        db_session.add(
            Task(
                id=f"orphan-bound-{i}-{uuid.uuid4().hex[:6]}",
                user_id=normal_user.id,
                media_file_id=media.id,
                task_type="analyze_transcript",
                status="in_progress",
                created_at=old,
                updated_at=old + timedelta(minutes=i),
            )
        )
    db_session.flush()

    orphaned = TaskDetectionService().identify_orphaned_tasks(db_session)

    assert len([t for t in orphaned if str(t.id).startswith("orphan-bound-")]) == 1


def test_files_out_of_retries_do_not_fill_the_retriable_batch(
    db_session, normal_user, batch_of_one
):
    """The oldest ERROR file has no retries left and stays in ERROR for good.

    Without the SQL filter it would be the one row every bounded pass reads, and the file
    behind it would never be retried.
    """
    _file(
        db_session,
        normal_user,
        status=FileStatus.ERROR,
        error_category=ErrorCategory.NETWORK_ERROR.value,
        retry_count=3,
    )
    eligible = _file(
        db_session,
        normal_user,
        status=FileStatus.ERROR,
        error_category=ErrorCategory.NETWORK_ERROR.value,
        retry_count=0,
    )

    youtube, transcription = TaskDetectionService().identify_retriable_error_files_split(
        db_session, youtube_batch_size=5, transcription_batch_size=5
    )

    assert [f.id for f in youtube + transcription] == [eligible.id]


def test_files_out_of_oom_retries_do_not_fill_the_oom_batch(db_session, normal_user, batch_of_one):
    _file(
        db_session,
        normal_user,
        status=FileStatus.ERROR,
        error_category=ErrorCategory.GPU_OOM.value,
        retry_count=50,
    )
    eligible = _file(
        db_session,
        normal_user,
        status=FileStatus.ERROR,
        error_category=ErrorCategory.GPU_OOM.value,
        retry_count=0,
    )

    assert [f.id for f in TaskDetectionService().identify_oom_error_files(db_session)] == [
        eligible.id
    ]


def test_recoverable_pending_errors_do_not_fill_the_unrecoverable_batch(
    db_session, normal_user, batch_of_one
):
    _file(
        db_session,
        normal_user,
        status=FileStatus.PENDING,
        file_size=0,
        storage_path="",
        last_error_message="Temporary network failure",
    )
    unrecoverable = _file(
        db_session,
        normal_user,
        status=FileStatus.PENDING,
        file_size=0,
        storage_path="",
        last_error_message="Video REMOVED by uploader",
    )

    found = TaskDetectionService().identify_stuck_pending_download_files(db_session)

    assert [f.id for f in found] == [unrecoverable.id]
