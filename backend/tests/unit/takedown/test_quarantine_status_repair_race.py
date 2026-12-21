"""The quarantine status repair never strands a file a concurrent release has freed (D-047, R1).

The repair reads the drifted rows and then writes ``status = QUARANTINED`` back. A release that
commits between the read and the write would otherwise be overwritten: the row reads
``is_quarantined = false`` and ``status = QUARANTINED``, release (which restores only a row that
still reads ``QUARANTINED`` while quarantined) has already run, and no sweep selects the status,
so the file shows as taken down for good. The repair reads under ``FOR UPDATE``, so the release
waits for it and then restores the status itself.

Two real connections on this module's clone database (``ddl_engine``), with real commits: the
release is the row write ``release_file`` makes, issued from the second connection right after
the repair's read, with a short ``lock_timeout`` so a held lock is seen at once rather than
waited for. Every row this test writes is deleted at the end.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.user import User
from app.services.takedown import quarantine_status_repair as repair_mod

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
def drifted_file(ddl_engine: Engine) -> Iterator[int]:
    """A committed quarantined file showing PROCESSING (no recorded prior status)."""
    with Session(ddl_engine) as db:
        owner = User(
            email=f"d047race_{uuid.uuid4().hex[:8]}@example.com",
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
            status=FileStatus.PROCESSING,
            is_quarantined=True,
        )
        db.add(row)
        db.commit()
        file_id, owner_id = int(row.id), int(owner.id)
    try:
        yield file_id
    finally:
        with ddl_engine.begin() as conn:
            conn.execute(text("DELETE FROM media_file WHERE id = :id"), {"id": file_id})
            conn.execute(text('DELETE FROM "user" WHERE id = :id'), {"id": owner_id})


def _release(ddl_engine: Engine, file_id: int, *, lock_timeout_ms: int | None) -> bool:
    """Release the row from a second connection; False when its lock is held elsewhere."""
    with ddl_engine.connect() as conn:
        if lock_timeout_ms is not None:
            conn.execute(text(f"SET lock_timeout = '{lock_timeout_ms}ms'"))
        try:
            conn.execute(RELEASE_SQL, {"id": file_id})
        except OperationalError:
            conn.rollback()
            return False
        conn.commit()
        return True


def test_a_release_landing_after_the_read_leaves_the_file_released(
    ddl_engine, drifted_file, monkeypatch
):
    released_during_repair: list[bool] = []
    real_read = repair_mod.drifted_quarantined_files

    def read_then_release(db, **kwargs):
        rows = real_read(db, **kwargs)
        if not released_during_repair:
            released_during_repair.append(_release(ddl_engine, drifted_file, lock_timeout_ms=200))
        return rows

    monkeypatch.setattr(repair_mod, "drifted_quarantined_files", read_then_release)

    with Session(ddl_engine) as db:
        repair_mod.repair_quarantine_status(db)
    if not released_during_repair[0]:
        # The repair held the row: the release waited for it, as release_file's lock would.
        assert _release(ddl_engine, drifted_file, lock_timeout_ms=None)

    with ddl_engine.connect() as conn:
        quarantined, status = conn.execute(
            text("SELECT is_quarantined, status FROM media_file WHERE id = :id"),
            {"id": drifted_file},
        ).one()
    assert quarantined is False
    assert status == FileStatus.PROCESSING.value
