"""No pooled connection is held while a failed run's retry is dispatched.

The engine worker runs with ``WORKER_DB_POOL_SIZE=2`` and no overflow. When an engine job
failed, ``finish_failed_run`` kept its Session's connection out (a refresh of the expired
file after its commit), ``schedule_file_retry`` held a second one around the dispatch, and
``dispatch_transcription_pipeline`` asked for a third: ``QueuePool limit of size 2 overflow 0
reached``, then "Could not dispatch the retry of file ...; failing it". A transient engine
failure became a permanent ERROR.

Like ``test_login_releases_connection.py`` this runs on a dedicated engine with the worker's
pool size, not the ``db_session`` savepoint harness (which always has a transaction open): the
pool's ``checkedout()`` when the dispatch starts is the measure, and the dispatch stand-in
opens its own session as the real one does.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from app.core.enums import FileStatus
from app.db.base import engine as app_engine
from app.models.media import MediaFile
from app.models.task import Task
from app.models.user import User
from app.services.transcription.error_categorization_service import ErrorCategorizationService
from tests.unit.support._fake_liveness_redis import install_fake_redis

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("engine_deployed")]

#: The engine worker's pool (``.env.example``: ``WORKER_DB_POOL_SIZE=2``, no overflow).
WORKER_POOL = 2


@pytest.fixture
def worker_engine() -> Iterator[Engine]:
    eng = create_engine(app_engine.url, pool_size=WORKER_POOL, max_overflow=0, pool_timeout=2)
    try:
        yield eng
    finally:
        eng.dispose()


@pytest.fixture
def worker_sessions(worker_engine: Engine, monkeypatch) -> sessionmaker:
    """Every session the policy and the retry dispatch open comes from the worker's pool."""
    factory = sessionmaker(bind=worker_engine, autoflush=False)
    monkeypatch.setattr("app.db.session_utils.SessionLocal", factory)
    monkeypatch.setattr("app.db.base.SessionLocal", factory)
    return factory


@pytest.fixture
def failed_run(worker_sessions: sessionmaker) -> Iterator[tuple[int, str]]:
    """A committed user, a PROCESSING file and its in-progress run: ``(file_id, task_id)``."""
    with worker_sessions() as db:
        user = User(
            email=f"retry_release_{uuid.uuid4().hex[:8]}@example.com",
            full_name="Retry Release",
            hashed_password="not-used",
            is_active=True,
            is_superuser=False,
            role="user",
            auth_type="local",
        )
        db.add(user)
        db.flush()
        media_file = MediaFile(
            uuid=str(uuid.uuid4()),
            user_id=user.id,
            filename="retry-release.wav",
            storage_path=f"user_{user.id}/retry-release.wav",
            file_size=1024,
            content_type="audio/wav",
            status=FileStatus.PROCESSING,
            retry_count=0,
        )
        db.add(media_file)
        db.flush()
        task = Task(
            id=f"rr-{uuid.uuid4()}",
            user_id=user.id,
            media_file_id=media_file.id,
            task_type="transcription",
            status="in_progress",
            progress=0.3,
            created_at=datetime.now(UTC) - timedelta(minutes=5),
        )
        db.add(task)
        db.commit()
        ids = (int(media_file.id), str(task.id), int(user.id))
    try:
        yield ids[0], ids[1]
    finally:
        with worker_sessions() as db:
            db.query(Task).filter(Task.media_file_id == ids[0]).delete()
            db.query(MediaFile).filter(MediaFile.id == ids[0]).delete()
            db.query(User).filter(User.id == ids[2]).delete()
            db.commit()


def test_a_transient_engine_failure_dispatches_its_retry_on_a_two_connection_pool(
    worker_engine, failed_run, monkeypatch
):
    from app.db.session_utils import session_scope
    from app.services.transcription.transcription_retry import RunOutcome
    from app.services.transcription.transcription_retry import finish_failed_run

    install_fake_redis(monkeypatch)
    monkeypatch.setattr(
        "app.services.notifications.transcription_notifications.send_progress_notification",
        lambda *_a, **_kw: None,
    )
    monkeypatch.setattr(
        "app.services.notifications.transcription_notifications.send_error_notification",
        lambda *_a: None,
    )
    file_id, task_id = failed_run
    held_at_dispatch: list[int] = []

    def dispatch(file_uuid: str, **_kw) -> str:
        held_at_dispatch.append(worker_engine.pool.checkedout())
        # The real dispatch reads the file and writes its new run in a session of its own.
        with session_scope() as db:
            db.query(MediaFile.id).filter(MediaFile.uuid == file_uuid).one()
        return f"rr-retry-{uuid.uuid4()}"

    monkeypatch.setattr("app.tasks.transcription.dispatch_transcription_pipeline", dispatch)

    outcome = finish_failed_run(
        task_id,
        file_id,
        ErrorCategorizationService.classify_failure("Read timeout on the model server"),
    )

    assert held_at_dispatch == [0], "no connection is held across the retry dispatch"
    assert outcome == RunOutcome.RETRIED
    with session_scope() as db:
        stored = db.query(MediaFile).filter(MediaFile.id == file_id).one()
        assert (stored.status, stored.retry_count) == (FileStatus.PENDING, 1)
