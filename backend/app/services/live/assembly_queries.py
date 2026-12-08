"""The statements the archive assembly needs over ``live_session`` and its file (repository layer).

Nothing here commits: the caller owns the transaction. Each read is one row by a unique key
(``live_session.uuid``, ``media_file.id``), so there is no plan to read.
"""

from __future__ import annotations

import uuid as uuid_pkg
from dataclasses import dataclass
from typing import TYPE_CHECKING
from typing import Any

from sqlalchemy import select

from app.models.live_session import LiveSession
from app.models.media import MediaFile

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


@dataclass(frozen=True)
class AssemblyTarget:
    """What the assembly task needs to know about one session, as plain data."""

    session_id: int
    media_file_id: int
    file_uuid: str
    state: str
    end_reason: str | None
    storage_path: str
    archive: dict[str, Any] | None


def assembly_target(db: Session, session_uuid: uuid_pkg.UUID) -> AssemblyTarget | None:
    """The session joined to its file, or ``None`` when either is gone."""
    row = db.execute(
        select(
            LiveSession.id,
            LiveSession.media_file_id,
            MediaFile.uuid,
            LiveSession.state,
            LiveSession.end_reason,
            MediaFile.storage_path,
            LiveSession.archive,
        )
        .join(MediaFile, MediaFile.id == LiveSession.media_file_id)
        .where(LiveSession.uuid == session_uuid)
    ).one_or_none()
    if row is None:
        return None
    session_id, file_id, file_uuid, state, reason, storage_path, archive = row
    return AssemblyTarget(
        int(session_id),
        int(file_id),
        str(file_uuid),
        str(state),
        reason,
        str(storage_path or ""),
        dict(archive) if archive else None,
    )


def attach_assembled(db: Session, media_file_id: int, object_key: str, size_bytes: int) -> bool:
    """Point the file at the assembled recording, under a row lock.

    Returns:
        ``False`` when the file already has another recording (the browser's backup replaced the
        engine's archive while it was being assembled); nothing is written then.
    """
    media = db.execute(
        select(MediaFile).where(MediaFile.id == media_file_id).with_for_update()
    ).scalar_one()
    if media.storage_path and media.storage_path != object_key:
        return False
    media.storage_path = object_key
    media.file_size = size_bytes
    media.content_type = "audio/wav"
    db.flush()
    return True


def merge_archive(db: Session, live_session_id: int, fields: dict[str, Any]) -> None:
    """Add ``fields`` to the session's ``archive`` document (a new dict, so the change is seen)."""
    row = db.execute(
        select(LiveSession).where(LiveSession.id == live_session_id).with_for_update()
    ).scalar_one()
    row.archive = {**(row.archive or {}), **fields}
    db.flush()
