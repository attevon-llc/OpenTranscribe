"""The transcription domain's statements are served by indexes and issue the statements they
should. Needs Postgres (``scripts/test/run-backend-tests.sh --throwaway-db``)."""

from __future__ import annotations

import uuid
from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest
from app_plan import capture

from app.models.media import Task
from app.services.transcription import pipeline_timing_queries as tq
from app.services.transcription import transcription_task_queries as taskq
from tests.fixtures.tag_world import make_file
from tests.fixtures.tag_world import make_user
from tests.unit.tags._plans import assert_indexed

pytestmark = pytest.mark.unit


def _task(db, owner, media_file, **columns) -> Task:
    row = Task(
        id=f"t-{uuid.uuid4().hex[:12]}",
        user_id=owner.id,
        media_file_id=media_file.id,
        task_type="transcription",
        status="in_progress",
        **columns,
    )
    db.add(row)
    db.commit()
    return row


def test_the_run_task_queries_are_served_by_indexes(db_session):
    owner = make_user(db_session, "trq")
    media = make_file(db_session, owner)
    task = _task(db_session, owner, media)
    now = datetime.now(UTC)
    calls = {
        "find_task": lambda: taskq.find_task(db_session, task.id),
        "find_task_for_update": lambda: taskq.find_task_for_update(db_session, task.id),
        "has_newer_transcription": lambda: taskq.has_newer_transcription(
            db_session, media.id, task.id, now - timedelta(hours=1)
        ),
        "count_active_transcription_tasks": lambda: taskq.count_active_transcription_tasks(
            db_session, owner.id
        ),
    }
    for name, call in calls.items():
        assert_indexed(db_session, capture(db_session, call), "task"), name


def test_the_lost_run_sweep_reads_the_active_tasks_in_one_statement(db_session):
    owner = make_user(db_session, "trsweep")
    media = make_file(db_session, owner)
    old = datetime.now(UTC) - timedelta(hours=2)
    task = _task(db_session, owner, media, created_at=old, updated_at=old)
    now = datetime.now(UTC)

    captured = capture(
        db_session,
        lambda: taskq.quiet_active_transcriptions(
            db_session, updated_before=now, created_before=now
        ),
    )

    assert len(captured) == 1
    assert_indexed(db_session, captured, "task")
    found = taskq.quiet_active_transcriptions(db_session, updated_before=now, created_before=now)
    assert task.id in {t.id for t in found}


def test_the_active_count_counts_only_pending_and_running_transcriptions(db_session):
    owner = make_user(db_session, "trcount")
    _task(db_session, owner, make_file(db_session, owner))
    _task(db_session, owner, make_file(db_session, owner)).status = "completed"
    db_session.commit()

    assert taskq.count_active_transcription_tasks(db_session, owner.id) == 1


def test_the_timing_queries_are_served_by_indexes(db_session):
    owner = make_user(db_session, "trtime")
    media = make_file(db_session, owner)
    started = datetime.now(UTC)
    row = {
        "task_id": f"t-{uuid.uuid4().hex[:12]}",
        "file_id": media.id,
        "stage": "asr",
        "source": "python",
        "started_at": started,
        "duration_ms": 10,
        "outcome": "success",
    }
    calls = {
        "get_timing_by_task_id": lambda: tq.get_timing_by_task_id(db_session, "none"),
        "list_recent_timing_rows": lambda: tq.list_recent_timing_rows(db_session, 10, owner.id),
        "insert_stage_records": lambda: tq.insert_stage_records(db_session, [row]),
        "file_audio_seconds": lambda: tq.file_audio_seconds(db_session, media.id),
        "stage_record_position": lambda: tq.stage_record_position(
            db_session, media.id, uuid.uuid4()
        ),
        "upsert_pipeline_timing": lambda: tq.upsert_pipeline_timing(
            db_session, {"task_id": row["task_id"], "file_id": media.id, "user_id": owner.id}
        ),
    }
    for name, call in calls.items():
        assert_indexed(db_session, capture(db_session, call)), name


def test_an_upsert_merges_into_the_row_of_the_same_task(db_session):
    owner = make_user(db_session, "trup")
    media = make_file(db_session, owner)
    task_id = f"t-{uuid.uuid4().hex[:12]}"
    base = {"task_id": task_id, "file_id": media.id, "user_id": owner.id}

    tq.upsert_pipeline_timing(db_session, {**base, "file_size_bytes": 1})
    tq.upsert_pipeline_timing(db_session, {**base, "file_size_bytes": 2})

    row = tq.get_timing_by_task_id(db_session, task_id)
    assert row is not None and row.file_size_bytes == 2
