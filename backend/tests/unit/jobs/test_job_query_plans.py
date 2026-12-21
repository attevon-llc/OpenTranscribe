"""The job services' statements plan over a library-sized world.

Every statement of ``file_job_queries``, ``task_row_queries`` and ``task_row_supersede_queries``
(the detection and recovery sweeps, the task-status writes, the lost-task and lease reads) is
captured and explained in natural mode as the request role (``app_plan``) over
``plan_worlds.LIBRARY_SEED``. Needs Postgres.

Asserted per statement: (a) no sequential scan of a big table, (b) no spill and no JIT
(``app_plan`` refuses both when it explains), (c) the batch reads (``IN`` of file ids, ``IN`` of
task ids) are ONE statement however many ids they carry.

One known exception, listed in ``SEQ_SCAN_ALLOWED``: the post-transcription sweep's candidate
read orders COMPLETED files by ``completed_at`` and no index serves that order yet.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Any

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from plan_worlds import LIBRARY_SEED
from sqlalchemy import text

from app.core.task_config import RECOVERY_SWEEP_BATCH_SIZE as B
from app.core.tenancy import UNSCOPED
from app.models.task import Task
from app.services.jobs import file_job_queries as fjq
from app.services.jobs import task_row_queries as trq
from app.services.jobs import task_row_supersede_queries as tsq
from app.services.jobs.task_detection_errors import UNRECOVERABLE_DOWNLOAD_ERRORS

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED

BIG_TABLES = ("media_file", "transcript_segment", "speaker", "chat_message", "user", "task")
#: Name -> why a sequential scan of a big table is accepted for it.
SEQ_SCAN_ALLOWED = {
    "completed_files_matured": (
        "ORDER BY completed_at, id over every COMPLETED file: needs an IndexSpec "
        "(completed_at, id) WHERE status = 'completed' in app/db/list_indexes.py"
    ),
}


def _calls(db: Any, h: Any) -> dict[str, Callable[[], object]]:
    fid = int(
        db.execute(
            text("SELECT min(id) FROM media_file WHERE user_id = :u"), {"u": h["big_a"]}
        ).scalar_one()
    )
    fids = [fid + i for i in range(10)]
    uuids = [
        str(r[0])
        for r in db.execute(text("SELECT uuid FROM media_file WHERE id = ANY(:i)"), {"i": fids})
    ]
    now = datetime.now(UTC)
    old = now - timedelta(hours=2)
    return {
        "get_media_file": lambda: fjq.get_media_file(db, fid),
        "media_files_by_id": lambda: fjq.media_files_by_id(db, fids),
        "count_active_url_imports": lambda: fjq.count_active_url_imports(db, h["big_a"], None),
        "count_files_not_in_statuses": lambda: fjq.count_files_not_in_statuses(
            db, uuids, ["completed"]
        ),
        "stuck_file_candidates": lambda: fjq.stuck_file_candidates(db, old, "x"),
        "stuck_file_candidates_one": lambda: fjq.stuck_file_candidates(db, old, "x", fid),
        "downloading_files": lambda: fjq.downloading_files(db, limit=B),
        "stranded_playlist_claims": lambda: fjq.stranded_playlist_claims(db, 1, "a", "b", "c"),
        "error_files_with_category": lambda: fjq.error_files_with_category(
            db, "gpu_oom", below_retry_count=3, limit=B
        ),
        "error_files_with_categories": lambda: fjq.error_files_with_categories(
            db, ["unknown"], below_retry_count=3, limit=B
        ),
        "processing_or_pending_files": lambda: fjq.processing_or_pending_files(
            db, None, UNSCOPED, limit=B
        ),
        "processing_or_pending_files_of_user": lambda: fjq.processing_or_pending_files(
            db, h["big_a"], UNSCOPED, limit=B
        ),
        "pending_download_error_files": lambda: fjq.pending_download_error_files(
            db, old, UNRECOVERABLE_DOWNLOAD_ERRORS, limit=B
        ),
        "processing_files_with_stale_update": lambda: fjq.processing_files_with_stale_update(
            db, old, limit=B
        ),
        "abandoned_file_candidates": lambda: fjq.abandoned_file_candidates(db, old, limit=B),
        "stale_pending_files": lambda: fjq.stale_pending_files(db, old),
        "completed_files_matured": lambda: fjq.completed_files_matured(db, now, 30),
        "file_ids_with_topics": lambda: fjq.file_ids_with_topics(db, fids),
        "file_ids_with_analytics": lambda: fjq.file_ids_with_analytics(db, fids),
        "file_ids_with_llm_speaker_suggestion": lambda: fjq.file_ids_with_llm_speaker_suggestion(
            db, fids
        ),
        "speaker_ids_of_file": lambda: fjq.speaker_ids_of_file(db, fid),
        "delete_transcript_segments": lambda: fjq.delete_transcript_segments(db, -1),
        "delete_speakers": lambda: fjq.delete_speakers(db, -1),
        "delete_analytics": lambda: fjq.delete_analytics(db, -1),
        "delete_task_rows": lambda: fjq.delete_task_rows(db, -1),
        "get_task": lambda: trq.get_task(db, "x"),
        "task_status_of": lambda: trq.task_status_of(db, "x"),
        "write_if_still_active": lambda: trq.write_if_still_active(db, "x", {"progress": 1.0}),
        "write_if_status": lambda: trq.write_if_status(db, "x", "waiting", {"status": "failed"}),
        "fail_listed_if_active": lambda: trq.fail_listed_if_active(
            db, ["x", "y"], {"progress": 1.0}
        ),
        "task_status_counts": lambda: trq.task_status_counts(db, fid, with_progress=True),
        "active_run_ids": lambda: trq.active_run_ids(db, "transcription"),
        "tasks_of_file": lambda: trq.tasks_of_file(db, fid),
        "tasks_of_files": lambda: trq.tasks_of_files(db, fids),
        "active_tasks_of_files": lambda: trq.active_tasks_of_files(db, fids),
        "active_task_counts": lambda: trq.active_task_counts(db, fids),
        "active_task_count": lambda: trq.active_task_count(db, fid),
        "file_ids_with_completed_task": lambda: trq.file_ids_with_completed_task(
            db, fids, "transcription"
        ),
        "task_keys_in_states": lambda: trq.task_keys_in_states(
            db, fids, ["transcription"], ["pending"]
        ),
        "task_keys_created_after": lambda: trq.task_keys_created_after(
            db, fids, ["transcription"], old
        ),
        "active_tasks_not_updated_since": lambda: trq.active_tasks_not_updated_since(
            db, old, limit=B, with_file=True
        ),
        "stuck_llm_tasks": lambda: trq.stuck_llm_tasks(db, old),
        "failed_by_recovery_tasks": lambda: trq.failed_by_recovery_tasks(db, "Task recovered", old),
        "superseded_active_rows": lambda: tsq.superseded_active_rows(db, 500),
        "count_superseded_active_rows": lambda: tsq.count_superseded_active_rows(db),
        "fail_superseded_active_rows": lambda: tsq.fail_superseded_active_rows(db, ["x", "y"]),
        "clear_active_task_pointers": lambda: tsq.clear_active_task_pointers(db, ["x"]),
        "reopen_pending_if_slot_free": lambda: tsq.reopen_pending_if_slot_free(db, {"x": "m"}),
        "supersede_active_siblings": lambda: tsq.supersede_active_siblings(
            db, media_file_id=fid, task_type="t", by_task_id="z"
        ),
    }


def _statements(db: Any, call: Callable[[], object]) -> list[dict[str, Any]]:
    plans = [app_explain(db, c, analyze=True) for c in capture(db, call)]
    assert plans, "the call issued no statement"
    return plans


def _case_ids() -> list[str]:
    # The names are fixed here so the parametrisation needs no database.
    return [
        "get_media_file",
        "media_files_by_id",
        "count_active_url_imports",
        "count_files_not_in_statuses",
        "stuck_file_candidates",
        "stuck_file_candidates_one",
        "downloading_files",
        "stranded_playlist_claims",
        "error_files_with_category",
        "error_files_with_categories",
        "processing_or_pending_files",
        "processing_or_pending_files_of_user",
        "pending_download_error_files",
        "processing_files_with_stale_update",
        "abandoned_file_candidates",
        "stale_pending_files",
        "completed_files_matured",
        "file_ids_with_topics",
        "file_ids_with_analytics",
        "file_ids_with_llm_speaker_suggestion",
        "speaker_ids_of_file",
        "delete_transcript_segments",
        "delete_speakers",
        "delete_analytics",
        "delete_task_rows",
        "get_task",
        "task_status_of",
        "write_if_still_active",
        "write_if_status",
        "fail_listed_if_active",
        "task_status_counts",
        "active_run_ids",
        "tasks_of_file",
        "tasks_of_files",
        "active_tasks_of_files",
        "active_task_counts",
        "active_task_count",
        "file_ids_with_completed_task",
        "task_keys_in_states",
        "task_keys_created_after",
        "active_tasks_not_updated_since",
        "stuck_llm_tasks",
        "failed_by_recovery_tasks",
        "superseded_active_rows",
        "count_superseded_active_rows",
        "fail_superseded_active_rows",
        "clear_active_task_pointers",
        "reopen_pending_if_slot_free",
        "supersede_active_siblings",
    ]


@pytest.mark.parametrize("name", _case_ids())
def test_each_job_statement_plans_without_a_big_table_scan(seed_session, seed_handle, name):
    calls = _calls(seed_session, seed_handle)
    assert set(calls) == set(_case_ids())
    for plan in _statements(seed_session, calls[name]):
        if name not in SEQ_SCAN_ALLOWED:
            assert_no_seq_scan(plan, BIG_TABLES)


def test_reopening_one_row_is_one_conditional_update_by_primary_key(seed_session):
    db = seed_session
    task = db.query(Task).filter(Task.status == "completed").first()
    assert task is not None
    plans = _statements(
        db, lambda: tsq.reopen_if_slot_free(db, task, {"progress": 1.0, "status": "completed"})
    )
    for plan in plans:
        assert_no_seq_scan(plan, BIG_TABLES)


def test_the_batch_reads_are_one_statement_however_many_ids_they_carry(seed_session, seed_handle):
    db = seed_session
    first = int(
        db.execute(
            text("SELECT min(id) FROM media_file WHERE user_id = :u"), {"u": seed_handle["big_a"]}
        ).scalar_one()
    )
    ids = list(range(first, first + 200))
    task_ids = [f"missing-{i}" for i in range(200)]
    for call in (
        lambda: fjq.media_files_by_id(db, ids),
        lambda: trq.tasks_of_files(db, ids),
        lambda: trq.active_task_counts(db, ids),
        lambda: trq.active_tasks_of_files(db, ids),
        lambda: trq.file_ids_with_completed_task(db, ids),
        lambda: tsq.fail_superseded_active_rows(db, task_ids),
        lambda: tsq.reopen_pending_if_slot_free(db, dict.fromkeys(task_ids, "m")),
    ):
        statements = [c for c in capture(db, call) if "SAVEPOINT" not in c.statement.upper()]
        assert len(statements) == 1, [c.statement[:80] for c in statements]
