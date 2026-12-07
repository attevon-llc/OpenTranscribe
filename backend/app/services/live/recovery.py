"""Recover a live session from the browser's own backup recording (issue #69, plan 13.3).

The browser records the same microphone stream with ``MediaRecorder`` while it streams to the
engine. When the engine dies, or its archive is incomplete, that backup is the recording. The
user posts it to ``POST /api/live/sessions/{uuid}/recover``; this module decides whether the
session may be recovered, and ends it ``recovered`` with the backup as the file's object (stored
at the normal upload path ``user_<uid>/file_<fid>/``), the draft built from the stored
checkpoints, and the batch pass started.

Three phases, no transaction held across the object store (``app/tasks/CLAUDE.md``):
:func:`prepare` reads and refuses early, the handler moves the bytes, :func:`finish` ends the
session in one claim. A session someone else ended meanwhile (the sweeper, the engine's
``SessionEnded``) is refused and the caller deletes what it stored.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.models.live_session import CONTROL_STATES
from app.services.live import archive_recovery
from app.services.live import checkpoints
from app.services.live import finalise
from app.services.live import session_queries as q
from app.services.live.errors import SessionNotFoundError
from app.services.live.errors import SessionStateError
from app.utils.filename import get_safe_storage_filename

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session

    from app.models.live_session import LiveSession

logger = logging.getLogger(__name__)

#: States in which the session has ended without a recording of its own.
ENDED_WITHOUT_AUDIO = ("ended", "abandoned")
REASON = "recovered"


@dataclass(frozen=True)
class Target:
    """Where the backup goes, decided before any byte moves."""

    storage_path: str
    file_uuid: str
    file_id: int


@dataclass(frozen=True)
class StoredBackup:
    """The backup, already in object storage."""

    storage_path: str
    size_bytes: int
    content_type: str


def _recoverable(row: LiveSession, storage_path: str) -> bool:
    if row.state in CONTROL_STATES:
        return row.state != "minted"
    return row.state in ENDED_WITHOUT_AUDIO and not storage_path


def prepare(db: Session, user_id: int, session_uuid: str, filename: str) -> Target:
    """Refuse a session that cannot be recovered, and name the object the backup will be.

    Raises:
        SessionNotFoundError: Not the caller's session (also for a stranger's: no oracle).
        SessionStateError: Nothing was recorded yet (``minted``), it already has a recording,
            or it was recovered.
    """
    row = q.get_owned_session(db, user_id, session_uuid)
    if row is None:
        raise SessionNotFoundError("Live session not found.")
    media = q.get_file(db, int(row.media_file_id))
    if not _recoverable(row, str(media.storage_path)):
        raise SessionStateError("This live session cannot be recovered.")
    target = Target(
        get_safe_storage_filename(filename, user_id, int(media.id)),
        str(media.uuid),
        int(media.id),
    )
    db.commit()  # ends the read transaction before the bytes move
    return target


def finish(
    db: Session,
    user_id: int,
    session_uuid: str,
    stored: StoredBackup,
    ports: finalise.Ports,
) -> None:
    """End the session ``recovered`` with the stored backup as its recording.

    Raises:
        SessionNotFoundError: Not the caller's session.
        SessionStateError: The session was ended by someone else meanwhile.
    """
    row = q.get_owned_session(db, user_id, session_uuid)
    if row is None:
        raise SessionNotFoundError("Live session not found.")
    session_id, file_id = int(row.id), int(row.media_file_id)
    ended = finalise.SessionEnd(
        reason=REASON,
        duration_s=checkpoints.last_duration_s(db, session_id),
        object_key=stored.storage_path,
        size_bytes=stored.size_bytes,
        sha256="",
        archive_complete=True,
        tail=(),
        asr_provider="ot-engine",
        asr_model="",
        content_type=stored.content_type,
    )
    if row.state in CONTROL_STATES:
        done = finalise.finalise_session(db, row, ended, ports, final_state="recovered")
    else:
        done = _attach(db, row, ended, ports.dispatch, file_id)
    if not done:
        raise SessionStateError("This live session cannot be recovered.")
    file_uuid = str(q.file_uuid_of(db, file_id))
    archive_recovery.discard_engine_archive(file_uuid)


def _attach(
    db: Session,
    row: LiveSession,
    ended: finalise.SessionEnd,
    dispatch: Callable[[str], str],
    file_id: int,
) -> bool:
    """Give a session that ended with no audio the backup as its recording and start the batch."""
    media = q.get_file_for_update(db, file_id)
    if row.state not in ENDED_WITHOUT_AUDIO or media.storage_path:
        db.commit()
        return False
    media.storage_path = ended.object_key
    media.file_size = ended.size_bytes
    media.content_type = ended.content_type
    previous, file_uuid, session_id = str(row.state), str(media.uuid), int(row.id)
    row.state = "recovered"
    row.end_reason = REASON
    db.commit()
    try:
        dispatch(file_uuid)
    except Exception:
        # Boundary: undo, so the user can post the backup again.
        db.rollback()
        q.revert_attached(db, session_id, file_id, previous)
        db.commit()
        raise
    return True
