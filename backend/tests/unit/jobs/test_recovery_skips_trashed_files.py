"""No automatic recovery, retry, re-drive or replay picks up a trashed file, until it is restored.

Owner ruling 2026-12-21: trashed jobs are in the trash for a reason. Every recovery selector
asks ``files.file_availability`` (trashed OR quarantined is unavailable) instead of the takedown
flag alone, so a file in the trash is left as it was; restoring it (``deleted_at`` cleared) puts
it back in front of the same selectors. Each selector is driven against the same file trashed,
then restored (the control that proves only the trash kept it out). Real Postgres.
"""

from __future__ import annotations

import json
import time
import uuid
from contextlib import contextmanager
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.models.task import Task
from app.services.engine_roles import redrive_queries as rq
from app.services.engine_roles.roles import EngineRole
from app.services.engine_roles.unavailable import UnavailableReason
from app.services.engine_roles.waiting import WaitingState
from app.services.engine_roles.waiting import waiting_message
from app.utils.task_utils import TASK_STATUS_WAITING
from tests.fixtures.media_rows import add_media_file
from tests.unit.jobs.test_quarantine_recovery_exclusion import OLD
from tests.unit.jobs.test_quarantine_recovery_exclusion import SELECTORS

pytestmark = pytest.mark.unit

TRASHED_AT = datetime.now(UTC) - timedelta(minutes=5)
#: The columns the trash writes together (``ck_media_file_trash_state``).
TRASHED: dict[str, Any] = {
    "deleted_at": TRASHED_AT,
    "purge_after": TRASHED_AT + timedelta(days=30),
    "trash_origin": "user",
}


def _trashed_candidate(db: Session, owner_id: int, selector: str) -> MediaFile:
    columns: dict[str, Any] = {
        "file_size": 5000,
        "upload_time": OLD,
        "task_last_update": OLD,
        "completed_at": OLD,
        **SELECTORS[selector][0],
        **TRASHED,
    }
    return add_media_file(db, owner_id, prefix="trash", commit=False, **columns)


def _restore(db: Session, row: MediaFile) -> None:
    row.deleted_at = row.purge_after = row.trash_origin = None
    db.flush()


@pytest.mark.parametrize("selector", SELECTORS)
def test_a_trashed_file_is_not_picked_and_its_restore_puts_it_back(
    db_session, normal_user, selector
):
    row = _trashed_candidate(db_session, normal_user.id, selector)

    assert row.id not in SELECTORS[selector][1](db_session)
    _restore(db_session, row)
    assert row.id in SELECTORS[selector][1](db_session)


# --- engine-role re-drive ----------------------------------------------------------------------


def _waiting_row(db: Session, user_id: int, media_file_id: int) -> Task:
    row = Task(
        id=f"trash-{uuid.uuid4()}",
        user_id=user_id,
        media_file_id=media_file_id,
        task_type="search_indexing",
        status=TASK_STATUS_WAITING,
        error_message=waiting_message(
            WaitingState(EngineRole.TEXT_EMBED, UnavailableReason.NOT_READY)
        ),
        created_at=datetime.now(UTC) - timedelta(hours=1),
        updated_at=datetime.now(UTC) - timedelta(minutes=30),
    )
    db.add(row)
    db.flush()
    return row


def _redrive_read(db: Session) -> set[str]:
    rows = rq.waiting_rows_by_role(db, ["search_indexing"], [r.value for r in EngineRole], 50)
    return {str(t.id) for t in rows.get(("search_indexing", EngineRole.TEXT_EMBED.value), [])}


def test_a_waiting_row_of_a_trashed_file_is_re_driven_only_after_its_restore(
    db_session, normal_user
):
    media = add_media_file(db_session, normal_user.id, commit=False, **TRASHED)
    row = _waiting_row(db_session, normal_user.id, media.id)

    assert row.id not in _redrive_read(db_session)
    _restore(db_session, media)
    assert row.id in _redrive_read(db_session)


# --- live assembly re-dispatch -----------------------------------------------------------------


def test_a_trashed_live_file_is_not_owed_an_assembly_until_its_restore(db_session, normal_user):
    from app.services.live import assembly_queries as aq
    from tests.unit.live.test_live_sweeper import _end
    from tests.unit.live.test_live_sweeper import _make

    session_row = _make(db_session, normal_user, "ended", 0)
    media = _end(session_row, db_session, "ended")
    for column, value in TRASHED.items():
        setattr(media, column, value)
    db_session.commit()

    assert aq.pending_assemblies(db_session, [media.uuid]) == []
    _restore(db_session, media)
    owed = aq.pending_assemblies(db_session, [media.uuid])
    assert {p.session_id for p in owed} == {session_row.id}


# --- the retry door ----------------------------------------------------------------------------


@contextmanager
def _bridged(db_session):
    yield db_session
    db_session.commit()


def test_the_retry_door_dispatches_nothing_for_a_trashed_file_until_its_restore(
    db_session, normal_user, monkeypatch
):
    from app.services.jobs.task_recovery_service import TaskRecoveryService

    monkeypatch.setattr(
        TaskRecoveryService, "_session_scope", staticmethod(lambda: _bridged(db_session))
    )
    dispatched: list[str] = []

    def _dispatch(file_uuid: str, **_options: Any) -> str:
        dispatched.append(file_uuid)
        return "run"

    monkeypatch.setattr(
        "app.services.transcription.pipeline_dispatch.dispatch_transcription_pipeline", _dispatch
    )
    monkeypatch.delenv("SKIP_CELERY", raising=False)
    media = add_media_file(db_session, normal_user.id, commit=True, **TRASHED)
    service = TaskRecoveryService()

    service.schedule_file_retry(int(media.id))
    assert dispatched == []
    _restore(db_session, media)
    db_session.commit()
    assert service.schedule_file_retry(int(media.id)) is True
    assert dispatched == [str(media.uuid)]


# --- the lost-task replay ----------------------------------------------------------------------


def test_an_llm_replay_of_a_trashed_file_is_not_sent(db_session, normal_user, monkeypatch):
    from app.core import task_replay as tr
    from app.services.jobs import lost_task_reclaim as reclaim
    from tests.unit.support._fake_liveness_redis import install_fake_redis

    fake = install_fake_redis(monkeypatch)
    monkeypatch.setattr(reclaim, "session_scope", lambda: _bridged(db_session))
    monkeypatch.setattr("app.db.session_utils.session_scope", lambda: _bridged(db_session))
    trashed = add_media_file(db_session, normal_user.id, commit=True, **TRASHED)
    task_id = f"replay-{uuid.uuid4()}"
    record = {
        "name": "ai.generate_summary",
        "args": [],
        "kwargs": {"file_uuid": str(trashed.uuid)},
        "recorded_at": time.time() - 600,
        "attempt": 0,
    }
    fake.hset(tr.REPLAY_HASH, task_id, json.dumps(record))
    sent: list[str] = []

    summary = reclaim.reclaim_lost_tasks(send_task=lambda name, **_o: sent.append(name))

    assert sent == []
    assert summary["unavailable"] == 1


# --- the restore restarts what recovery skipped ------------------------------------------------


@pytest.fixture
def quiet_stamp(monkeypatch) -> None:
    from app.services.search import availability_stamp

    monkeypatch.setattr(
        availability_stamp,
        "stamp_files",
        lambda ids, value, **_kw: availability_stamp.StampOutcome(updated=len(list(ids))),
    )
    monkeypatch.setattr(availability_stamp, "dispatch_reconcile", lambda ids: None)


def test_a_file_left_pending_in_the_trash_is_started_by_its_restore(
    db_session, normal_user, monkeypatch, quiet_stamp
):
    """Recovery skips a trashed file, so the restore is what starts a PENDING file with no run
    queued (the retry door deferred it while it was in the trash)."""
    from app.core.enums import FileStatus
    from app.services.jobs.task_recovery_service import TaskRecoveryService
    from app.services.trash import trash_service

    monkeypatch.setattr(
        TaskRecoveryService, "_session_scope", staticmethod(lambda: _bridged(db_session))
    )
    dispatched: list[str] = []

    def _dispatch(file_uuid: str, **_options: Any) -> str:
        dispatched.append(file_uuid)
        return "run"

    monkeypatch.setattr(
        "app.services.transcription.pipeline_dispatch.dispatch_transcription_pipeline", _dispatch
    )
    monkeypatch.delenv("SKIP_CELERY", raising=False)
    media = add_media_file(
        db_session, normal_user.id, commit=True, status=FileStatus.PENDING, **TRASHED
    )
    assert TaskRecoveryService().schedule_file_retry(int(media.id)) is True
    assert dispatched == []

    restored, _ = trash_service.restore_files(
        db_session, [media], actor=normal_user, request=None, bypass=None
    )

    assert [f.id for f in restored] == [media.id]
    assert dispatched == [str(media.uuid)]


def test_a_restore_starts_nothing_for_a_file_with_a_run_queued(
    db_session, normal_user, monkeypatch, quiet_stamp
):
    """Control: a PENDING file whose run is still queued is not dispatched twice."""
    from app.core.enums import FileStatus
    from app.services.trash import trash_service

    dispatched: list[str] = []

    def _dispatch(file_uuid: str, **_options: Any) -> str:
        dispatched.append(file_uuid)
        return "run"

    monkeypatch.setattr(
        "app.services.transcription.pipeline_dispatch.dispatch_transcription_pipeline", _dispatch
    )
    monkeypatch.delenv("SKIP_CELERY", raising=False)
    media = add_media_file(
        db_session, normal_user.id, commit=True, status=FileStatus.PENDING, **TRASHED
    )
    run = _waiting_row(db_session, normal_user.id, media.id)
    run.status = "pending"
    db_session.commit()

    trash_service.restore_files(db_session, [media], actor=normal_user, request=None, bypass=None)

    assert dispatched == []


def test_the_retry_reset_leaves_a_trashed_file_as_it_was(db_session, normal_user, monkeypatch):
    from app.core.enums import FileStatus
    from app.services.jobs import file_retry

    monkeypatch.setattr(file_retry, "transcript_is_regenerable", lambda db, f: True)
    media = add_media_file(
        db_session, normal_user.id, commit=True, status=FileStatus.ERROR, retry_count=1, **TRASHED
    )

    assert file_retry.reset_file_for_retry(db_session, int(media.id)) is False
    db_session.expire_all()
    stored = db_session.get(MediaFile, media.id)
    assert (stored.status, stored.retry_count) == (FileStatus.ERROR, 1)
    _restore(db_session, media)
    assert file_retry.reset_file_for_retry(db_session, int(media.id)) is True
