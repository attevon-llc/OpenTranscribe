"""Stuck-file recovery leaves a live recording to the live sweeper (plan section 4.3, MP 6.6).

A live file sits in ``PROCESSING`` with no Celery task for as long as the session runs, which is
exactly what every recovery selector reads as "stuck". While its session is not ``ended`` the
sweeper is its recovery; once it is ``ended`` the file is an ordinary one again. Each selector is
driven against the same file twice: with an open session (excluded) and with an ended one (the
control that proves the selector would otherwise return it). Real Postgres.
"""

from __future__ import annotations

from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest
from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import explain_last
from sqlalchemy import select
from sqlalchemy import text

from app.models.live_session import STATES
from app.models.media import FileStatus
from app.models.media import MediaFile
from app.models.media import exclude_open_live_files
from app.services.jobs.stuck_file_recovery import check_for_stuck_files
from app.services.jobs.task_detection_service import TaskDetectionService
from app.services.live import session_queries as q

pytestmark = pytest.mark.unit

OLD = datetime.now(UTC) - timedelta(hours=5)


@pytest.fixture
def live_file(db_session, normal_user) -> MediaFile:
    """A live recording that every selector's filters would otherwise pick."""
    row = q.create_live_file(db_session, user_id=normal_user.id, organization_id=None, title="live")
    row.file_size = 5000  # the selectors that need bytes or a source
    row.task_last_update = OLD
    row.upload_time = OLD
    q.create_session(
        db_session,
        media_file_id=row.id,
        user_id=normal_user.id,
        organization_id=None,
        engine_id="e",
        language="en",
        engine_requested="auto",
        engine_resolved="parakeet",
    )
    db_session.flush()
    return row


def _set_state(db, live_file, state: str) -> None:
    db.execute(
        text("UPDATE live_session SET state = :s WHERE media_file_id = :f"),
        {"s": state, "f": live_file.id},
    )


def _ids(files) -> set[int]:
    return {int(f.id) for f in files}


SELECTORS = {
    "stuck_without_celery_tasks": lambda db: _ids(
        TaskDetectionService().identify_stuck_files_without_active_celery_tasks(db)
    ),
    "abandoned": lambda db: _ids(TaskDetectionService().identify_abandoned_files(db)[0]),
    "processing_without_tasks": lambda db: _ids(
        TaskDetectionService()._find_processing_files_without_tasks(db)
    ),
    "user_problem_files": lambda db: _ids(TaskDetectionService().find_user_problem_files(db)),
    "stuck_file_recovery": lambda db: {int(i) for i in check_for_stuck_files(db, 0.001)},
}


@pytest.mark.parametrize("selector", SELECTORS)
@pytest.mark.parametrize("state", [s for s in STATES if s != "ended"])
def test_a_live_file_with_an_unfinished_session_is_not_picked(
    db_session, live_file, selector, state
):
    _set_state(db_session, live_file, state)

    assert live_file.id not in SELECTORS[selector](db_session)


@pytest.mark.parametrize("selector", SELECTORS)
def test_the_same_file_is_picked_once_its_session_has_ended(db_session, live_file, selector):
    """Control: the selector does return this file; only the open session kept it out."""
    _set_state(db_session, live_file, "ended")

    assert live_file.id in SELECTORS[selector](db_session)


def test_an_ordinary_processing_file_is_still_picked(db_session, normal_user, live_file):
    plain = MediaFile(
        user_id=normal_user.id,
        filename="plain.wav",
        storage_path="plain/a.wav",
        file_size=5000,
        content_type="audio/wav",
        status=FileStatus.PROCESSING,
        task_last_update=OLD,
        upload_time=OLD,
    )
    db_session.add(plain)
    db_session.flush()

    for selector in SELECTORS.values():
        assert plain.id in selector(db_session)


def test_the_predicate_looks_a_candidates_session_up_by_its_unique_key(db_session, live_file):
    # Every recovery selector ANDs the predicate onto its own narrow candidate set; here the
    # candidate is one file. Explaining it over the whole ``media_file`` table instead made the
    # plan's cost (and so ``app_plan``'s JIT refusal) depend on how many files the database holds.
    candidate = live_file.id
    plan = explain_last(
        db_session,
        lambda: db_session.execute(
            select(MediaFile.id).where(MediaFile.id == candidate, exclude_open_live_files())
        ).all(),
        forced=True,
    )

    assert_index_used(plan, "live_session_media_file_id_key")
    assert_no_seq_scan(plan, "live_session")
