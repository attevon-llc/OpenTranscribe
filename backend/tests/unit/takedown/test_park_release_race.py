"""Parking a run of a taken-down file never strands a file a concurrent release has freed.

Parking retires the run and records PENDING behind the takedown, for the release to start. It
reads ``is_quarantined`` first: a release that commits between that read and the PENDING write
would leave the released file PENDING with no run queued. The park re-checks under the row lock
and writes while holding it, so a release either lands before (nothing is parked) or waits (it
then sees PENDING and starts the file).

Two real connections on this module's clone database (``ddl_engine``), with real commits; the
release is the row write ``release_file`` makes, with a short ``lock_timeout`` so a held lock is
seen at once. Every row a test writes is deleted at the end.
"""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Iterator

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.task import Task
from app.models.user import User
from app.services.transcription import transcription_retry as retry_mod
from tests.unit.support._fake_liveness_redis import install_fake_redis

pytestmark = pytest.mark.unit

#: The row write ``release_file`` makes (takedown_service.release_file), as one statement.
RELEASE_SQL = text(
    """
    UPDATE media_file
       SET is_quarantined = false,
           status = CASE WHEN status = 'quarantined'
                         THEN coalesce(pre_quarantine_status, 'completed') ELSE status END,
           pre_quarantine_status = NULL
     WHERE id = :id
    """
)


@pytest.fixture
def taken_run(ddl_engine: Engine, monkeypatch) -> Iterator[tuple[int, str]]:
    """A committed file under takedown with a run in progress: ``(file_id, task_id)``."""
    install_fake_redis(monkeypatch)

    @contextlib.contextmanager
    def _scope():
        with Session(ddl_engine, autoflush=False) as db:
            yield db
            db.commit()

    monkeypatch.setattr(retry_mod, "session_scope", _scope)
    monkeypatch.setattr(retry_mod, "release_reservation", lambda **_kwargs: None)
    task_id = f"park-{uuid.uuid4()}"
    with Session(ddl_engine) as db:
        owner = User(
            email=f"parkrace_{uuid.uuid4().hex[:8]}@example.com",
            full_name="race owner",
            hashed_password="x",
            is_active=True,
            is_superuser=False,
            role="user",
        )
        db.add(owner)
        db.flush()
        row = MediaFile(
            uuid=uuid.uuid4(),
            user_id=owner.id,
            filename="race.wav",
            storage_path="media/test/race.wav",
            content_type="audio/wav",
            file_size=1,
            status=FileStatus.QUARANTINED,
            pre_quarantine_status=FileStatus.PROCESSING.value,
            is_quarantined=True,
        )
        db.add(row)
        db.flush()
        db.add(
            Task(
                id=task_id,
                user_id=owner.id,
                media_file_id=row.id,
                task_type="transcription",
                status="in_progress",
            )
        )
        db.commit()
        file_id, owner_id = int(row.id), int(owner.id)
    try:
        yield file_id, task_id
    finally:
        with ddl_engine.begin() as conn:
            conn.execute(text("DELETE FROM task WHERE id = :id"), {"id": task_id})
            conn.execute(text("DELETE FROM media_file WHERE id = :id"), {"id": file_id})
            conn.execute(text('DELETE FROM "user" WHERE id = :id'), {"id": owner_id})


def _release(ddl_engine: Engine, file_id: int) -> bool:
    """Release the row from a second connection; False when its lock is held elsewhere."""
    with ddl_engine.connect() as conn:
        conn.execute(text("SET lock_timeout = '200ms'"))
        try:
            conn.execute(RELEASE_SQL, {"id": file_id})
        except OperationalError:
            conn.rollback()
            return False
        conn.commit()
        return True


def _release_after_the_read(ddl_engine: Engine, file_id: int, monkeypatch) -> None:
    real_read = retry_mod.get_file_by_id

    def read_then_release(db, wanted):
        media_file = real_read(db, wanted)
        assert _release(ddl_engine, file_id)
        return media_file

    monkeypatch.setattr(retry_mod, "get_file_by_id", read_then_release)


def _state(ddl_engine: Engine, file_id: int, task_id: str) -> tuple[bool, str, str | None, str]:
    with ddl_engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT m.is_quarantined, m.status, m.pre_quarantine_status, t.status"
                " FROM media_file m JOIN task t ON t.media_file_id = m.id"
                " WHERE m.id = :id AND t.id = :task"
            ),
            {"id": file_id, "task": task_id},
        ).one()
    return (bool(row[0]), str(row[1]), row[2], str(row[3]))


def test_a_release_landing_after_the_read_is_not_parked(ddl_engine, taken_run, monkeypatch):
    file_id, task_id = taken_run
    _release_after_the_read(ddl_engine, file_id, monkeypatch)

    assert retry_mod.park_quarantined_run(task_id) is None

    assert _state(ddl_engine, file_id, task_id) == (False, "processing", None, "in_progress")


def test_the_park_holds_the_row_until_its_pending_write_is_committed(
    ddl_engine, taken_run, monkeypatch
):
    file_id, task_id = taken_run
    released_mid_park: list[bool] = []
    real_retire = retry_mod._retire_run

    def release_then_retire(db, *args):
        released_mid_park.append(_release(ddl_engine, file_id))
        real_retire(db, *args)

    monkeypatch.setattr(retry_mod, "_retire_run", release_then_retire)

    assert retry_mod.park_quarantined_run(task_id) == retry_mod.RunOutcome.PARKED

    assert released_mid_park == [False]
    assert _state(ddl_engine, file_id, task_id) == (True, "quarantined", "pending", "failed")


def test_a_failed_run_whose_file_is_released_before_the_park_is_retried(
    ddl_engine, taken_run, monkeypatch
):
    """The retry door's side of the same race: released in between, so it retries as usual."""
    file_id, task_id = taken_run
    dispatched: list[int] = []

    def _dispatch(media_file_id: int, _countdown: int | None) -> bool:
        dispatched.append(media_file_id)
        return True

    monkeypatch.setattr(retry_mod, "_dispatch_retry", _dispatch)
    _release_after_the_read(ddl_engine, file_id, monkeypatch)
    failure = retry_mod.ErrorCategorizationService.classify_failure(
        "Connection reset by peer while uploading to object storage"
    )

    assert retry_mod.finish_failed_run(task_id, file_id, failure) == retry_mod.RunOutcome.RETRIED

    assert dispatched == [file_id]
    assert _state(ddl_engine, file_id, task_id) == (False, "pending", None, "failed")
    with ddl_engine.connect() as conn:
        retries = conn.execute(
            text("SELECT retry_count FROM media_file WHERE id = :id"), {"id": file_id}
        ).scalar_one()
    assert retries == 1
