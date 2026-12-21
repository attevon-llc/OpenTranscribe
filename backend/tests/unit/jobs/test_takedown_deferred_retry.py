"""No automatic retry dispatches a file under takedown, and release restarts what was held back.

``schedule_file_retry`` is the one door every automatic retry goes through (the recovery sweeps,
the stuck-task steps, startup recovery, a run's own transient-failure retry). For a quarantined
file it dispatches nothing: the file stays PENDING (recorded in ``pre_quarantine_status``), and
``release_file`` starts a file it restores to PENDING that nothing is queued for (review R3,
S2, S3 of D-046). A run that fails on a quarantined file is retired as ``PARKED``, not
``RETRIED``: no replacement run owns the temp audio, so the stage must release it.

Real rows; Redis is the dict-backed liveness stand-in; the pipeline dispatch is recorded.
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock

import pytest
from sqlalchemy.orm import Session

from app.core.enums import FileStatus
from app.core.task_config import TaskRecoveryConfig
from app.models.media import MediaFile
from app.models.task import Task
from app.services.jobs.task_recovery_service import TaskRecoveryService
from app.services.takedown.takedown_service import TakedownActor
from app.services.takedown.takedown_service import quarantine_file
from app.services.takedown.takedown_service import release_file
from app.services.transcription.error_categorization_service import ErrorCategorizationService
from app.services.transcription.transcription_retry import RunOutcome
from app.services.transcription.transcription_retry import finish_failed_run
from app.tasks.jobs import recovery
from tests.unit.support._fake_liveness_redis import install_fake_redis

pytestmark = pytest.mark.usefixtures("engine_deployed")

CONFIG = TaskRecoveryConfig(STALENESS_THRESHOLD=300)


@contextmanager
def _bridged(db_session):
    yield db_session
    db_session.commit()


@pytest.fixture
def world(db_session, monkeypatch) -> list[str]:
    """Bridge every session onto the test's; record pipeline dispatches; mute side effects."""
    install_fake_redis(monkeypatch)
    for target in (
        "app.services.transcription.transcription_retry.session_scope",
        "app.tasks.jobs.recovery.session_scope",
    ):
        monkeypatch.setattr(target, lambda: _bridged(db_session))
    monkeypatch.setattr(
        TaskRecoveryService, "_session_scope", staticmethod(lambda: _bridged(db_session))
    )
    dispatched: list[str] = []

    def _dispatch(file_uuid: str, **_options: Any) -> str:
        dispatched.append(file_uuid)
        return f"run-{len(dispatched)}"

    monkeypatch.setattr(
        "app.services.transcription.pipeline_dispatch.dispatch_transcription_pipeline", _dispatch
    )
    monkeypatch.setattr(
        "app.core.broker_orphans.discard_run_deliveries", lambda run_id, client=None: 0
    )
    for target in (
        "app.services.notifications.transcription_notifications.send_error_notification",
        "app.services.notifications.transcription_notifications.send_progress_notification",
        "app.services.chat.retrieval_cache.bump_corpus_version",
        "app.services.takedown.takedown_service.notify_owner_takedown",
        "app.services.takedown.takedown_service.notify_owner_release",
        "app.services.takedown.takedown_service.audit_takedown",
    ):
        monkeypatch.setattr(target, MagicMock())
    return dispatched


def _file(db, owner, **columns) -> MediaFile:
    values: dict[str, Any] = {
        "uuid": uuid.uuid4(),
        "user_id": owner.id,
        "filename": "held.wav",
        "storage_path": "",
        "file_size": 1024,
        "content_type": "audio/wav",
        "status": FileStatus.PROCESSING,
        "retry_count": 0,
        "task_last_update": datetime.now(UTC) - timedelta(minutes=20),
        **columns,
    }
    row = MediaFile(**values)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _run(db, owner, media_file, task_type: str = "transcription") -> Task:
    now = datetime.now(UTC)
    task = Task(
        id=f"held-{uuid.uuid4()}",
        user_id=owner.id,
        media_file_id=media_file.id,
        task_type=task_type,
        status="in_progress",
        progress=0.3,
        created_at=now - timedelta(hours=8),
        updated_at=now - timedelta(hours=7),
    )
    db.add(task)
    db.commit()
    return task


def _take_down(db, media_file, admin) -> None:
    quarantine_file(
        db,
        media_file,
        actor=TakedownActor.platform(admin),
        reason="test takedown",
        operator_action_reason="test",
        legal_hold=False,
    )


def _reload(db: Session, media_file: MediaFile) -> MediaFile:
    db.expire_all()
    stored = db.get(MediaFile, media_file.id)
    assert stored is not None
    return stored


def _one_health_check_pass(db) -> None:
    summary: dict[str, Any] = {}
    recovery._sweep_superseded_rows(db, summary)
    recovery._recover_stuck_tasks_and_inconsistent_files(db, summary)
    recovery._recover_stuck_files(db, summary)
    recovery._recover_oom_and_retriable_errors(db, summary)
    recovery._recover_stale_pending_llm_and_false_positive(db, summary)


def test_a_parked_run_restarts_once_when_its_file_is_released(
    db_session, normal_user, admin_user, world
):
    media_file = _file(db_session, normal_user)
    run = _run(db_session, normal_user, media_file)
    _take_down(db_session, media_file, admin_user)

    assert TaskRecoveryService(config=CONFIG).recover_stuck_task(db_session, run) is True
    assert world == []

    release_file(
        db_session, _reload(db_session, media_file), actor=TakedownActor.platform(admin_user)
    )
    assert world == [str(media_file.uuid)]
    assert _reload(db_session, media_file).status == FileStatus.PENDING

    _one_health_check_pass(db_session)

    assert world == [str(media_file.uuid)]
    assert _reload(db_session, media_file).status == FileStatus.PENDING


def test_a_release_restarts_nothing_when_the_file_has_a_run_queued(
    db_session, normal_user, admin_user, world
):
    """Control: a PENDING file whose run is still queued is not dispatched twice."""
    media_file = _file(db_session, normal_user, status=FileStatus.PENDING)
    run = _run(db_session, normal_user, media_file)
    run.status = "pending"
    db_session.commit()
    _take_down(db_session, media_file, admin_user)

    release_file(
        db_session, _reload(db_session, media_file), actor=TakedownActor.platform(admin_user)
    )

    assert world == []
    assert _reload(db_session, media_file).status == FileStatus.PENDING


def test_the_automatic_retry_door_defers_a_quarantined_file(
    db_session, normal_user, admin_user, world
):
    media_file = _file(db_session, normal_user)
    _take_down(db_session, media_file, admin_user)

    assert TaskRecoveryService(config=CONFIG).schedule_file_retry(int(media_file.id)) is True

    assert world == []


def test_the_automatic_retry_door_dispatches_a_free_file(db_session, normal_user, world):
    """Control for the test above: the stub records a real dispatch."""
    media_file = _file(db_session, normal_user)

    assert TaskRecoveryService(config=CONFIG).schedule_file_retry(int(media_file.id)) is True

    assert world == [str(media_file.uuid)]


def test_a_drifted_row_is_not_redispatched_by_the_stuck_task_step(db_session, normal_user, world):
    """S3: a quarantined row still showing PROCESSING (before the startup repair has run)."""
    media_file = _file(db_session, normal_user, is_quarantined=True)
    stuck = _run(db_session, normal_user, media_file, task_type="analytics")

    TaskRecoveryService(config=CONFIG).recover_stuck_task(db_session, stuck)

    assert world == []
    stored = _reload(db_session, media_file)
    assert stored.is_quarantined is True
    assert stored.pre_quarantine_status == FileStatus.PENDING.value


def test_a_run_that_fails_on_a_quarantined_file_is_parked_not_retried(
    db_session, normal_user, admin_user, world
):
    media_file = _file(db_session, normal_user)
    run = _run(db_session, normal_user, media_file)
    _take_down(db_session, media_file, admin_user)
    failure = ErrorCategorizationService.classify_failure(
        "Connection reset by peer while uploading to object storage"
    )

    outcome = finish_failed_run(str(run.id), int(media_file.id), failure)

    assert outcome == RunOutcome.PARKED
    assert world == []
    stored = _reload(db_session, media_file)
    assert stored.status == FileStatus.QUARANTINED
    assert stored.pre_quarantine_status == FileStatus.PENDING.value


def test_the_broker_reaper_parks_a_quarantined_files_orphaned_stage(
    db_session, normal_user, admin_user, world, monkeypatch
):
    """R4: the dead worker's stage message is discarded, not put back at the queue's front."""
    from app.core import broker_orphans
    from app.core.broker_orphans import UnackedDelivery
    from app.services.transcription import orphan_reaper

    restored: list[str] = []
    discarded: list[str] = []
    monkeypatch.setattr(
        broker_orphans, "restore_to_front", lambda tag, connection=None: restored.append(tag)
    )
    monkeypatch.setattr(
        broker_orphans, "discard_delivery", lambda client, tag: discarded.append(tag)
    )
    media_file = _file(db_session, normal_user)
    run = _run(db_session, normal_user, media_file)
    _take_down(db_session, media_file, admin_user)
    delivery = UnackedDelivery(
        tag="tag-1",
        queue="gpu",
        exchange="gpu",
        task_name="transcription.gpu_transcribe",
        stage_id="stage-1",
        run_id=str(run.id),
        file_uuid=str(media_file.uuid),
        delivered_at=None,
        eta=None,
    )

    outcome = orphan_reaper._requeue_or_fail(delivery, client=None, connection=None)

    assert outcome == "parked"
    assert (restored, discarded, world) == ([], ["tag-1"], [])
    db_session.expire_all()
    assert db_session.get(Task, run.id).status == "failed"
    stored = _reload(db_session, media_file)
    assert stored.status == FileStatus.QUARANTINED
    assert stored.pre_quarantine_status == FileStatus.PENDING.value


def test_the_broker_reaper_keeps_the_message_of_a_file_released_before_the_park(
    monkeypatch,
):
    """Nothing was parked, so the run is current again: its message is not thrown away."""
    from app.core import broker_orphans
    from app.services.transcription import orphan_reaper
    from app.services.transcription import transcription_retry

    discarded: list[str] = []
    monkeypatch.setattr(
        broker_orphans, "discard_delivery", lambda client, tag: discarded.append(tag)
    )
    monkeypatch.setattr(transcription_retry, "run_status", lambda _run_id: "parked")
    monkeypatch.setattr(transcription_retry, "park_quarantined_run", lambda _run_id: None)
    delivery = broker_orphans.UnackedDelivery(
        tag="tag-3",
        queue="gpu",
        exchange="gpu",
        task_name="transcription.gpu_transcribe",
        stage_id="stage-3",
        run_id="run-3",
        file_uuid="file-3",
        delivered_at=None,
        eta=None,
    )

    assert orphan_reaper._requeue_or_fail(delivery, client=None, connection=None) == "skipped"
    assert discarded == []


def test_the_broker_reaper_drops_a_trashed_files_orphaned_stage_and_leaves_the_run(
    db_session, normal_user, world, monkeypatch
):
    """Owner ruling 2026-12-21: no automatic path runs a trashed file. The message is discarded
    (it is not redelivered into the trash); the run is left for the lost-run recovery to pick up
    once the file is restored."""
    from app.core import broker_orphans
    from app.core.broker_orphans import UnackedDelivery
    from app.services.transcription import orphan_reaper

    restored: list[str] = []
    discarded: list[str] = []
    monkeypatch.setattr(
        broker_orphans, "restore_to_front", lambda tag, connection=None: restored.append(tag)
    )
    monkeypatch.setattr(
        broker_orphans, "discard_delivery", lambda client, tag: discarded.append(tag)
    )
    when = datetime.now(UTC) - timedelta(minutes=5)
    media_file = _file(
        db_session,
        normal_user,
        deleted_at=when,
        purge_after=when + timedelta(days=30),
        trash_origin="user",
    )
    run = _run(db_session, normal_user, media_file)
    delivery = UnackedDelivery(
        tag="tag-2",
        queue="gpu",
        exchange="gpu",
        task_name="transcription.gpu_transcribe",
        stage_id="stage-2",
        run_id=str(run.id),
        file_uuid=str(media_file.uuid),
        delivered_at=None,
        eta=None,
    )

    outcome = orphan_reaper._requeue_or_fail(delivery, client=None, connection=None)

    assert outcome == "trashed"
    assert (restored, discarded, world) == ([], ["tag-2"], [])
    db_session.expire_all()
    assert db_session.get(Task, run.id).status == "in_progress"


def test_a_released_live_file_whose_assembly_was_held_back_is_assembled(
    db_session, normal_user, admin_user, world, monkeypatch
):
    """D-046 S6: release queues the assembly the takedown held back; nothing else is started."""
    from types import SimpleNamespace

    from sqlalchemy import update

    from app.core.celery import celery_app
    from app.models.live_session import LiveSession
    from app.services.live import session_queries as live_q
    from app.services.takedown.release_restart import ASSEMBLE_TASK
    from app.tasks.live.live_assembly import assemble_live_archive

    assert assemble_live_archive.name == ASSEMBLE_TASK
    queued: list[str] = []

    def _send(name: str, args: list[str], **_options: Any) -> SimpleNamespace:
        if name == ASSEMBLE_TASK:
            queued.extend(args)
        return SimpleNamespace(id="task")

    monkeypatch.setattr(celery_app, "send_task", _send)
    media_file = live_q.create_live_file(
        db_session, user_id=normal_user.id, organization_id=None, title="live"
    )
    session = live_q.create_session(
        db_session,
        media_file_id=media_file.id,
        user_id=normal_user.id,
        organization_id=None,
        engine_id="e",
        language="en",
        engine_requested="auto",
        engine_resolved="parakeet",
    )
    db_session.execute(
        update(LiveSession)
        .where(LiveSession.id == session.id)
        .values(state="ended", end_reason="client_stop")
    )
    db_session.commit()
    _take_down(db_session, media_file, admin_user)

    release_file(
        db_session, _reload(db_session, media_file), actor=TakedownActor.platform(admin_user)
    )

    assert queued == [str(session.uuid)]
    assert world == []
