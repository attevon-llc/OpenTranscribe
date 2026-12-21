"""Recover a live session from the browser's own backup recording (issue #69, plan 13.3).

The browser records the same microphone stream with ``MediaRecorder`` while it streams to the
engine. When the engine dies, or its archive is incomplete, that backup is the recording. The
user posts it to ``POST /api/live/sessions/{uuid}/recover``; this module decides whether the
session may be recovered, and ends it ``recovered`` with the backup as the file's object (stored
at the normal upload path ``user_<uid>/file_<fid>/``), the draft built from the stored
checkpoints, and the batch pass started.

A session that ended with the engine's own recording that is incomplete (holes, or a refused
assembly) is recoverable too (owner decision O-4, ``recording_state.recoverable``): the backup
replaces the engine's recording, the batch pass runs again on it, and the engine's archive is
deleted once the file points at the backup. The legal-hold refusal comes first, in the handler,
before any byte is stored.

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
from app.services.files.file_availability import is_unavailable
from app.services.live import archive_recovery
from app.services.live import checkpoints
from app.services.live import finalise
from app.services.live import recording_state
from app.services.live import session_queries as q
from app.services.live.errors import SessionNotFoundError
from app.services.live.errors import SessionStateError
from app.services.takedown.held_content import hold_stored_content
from app.services.takedown.takedown_processing_hold import refuse_if_under_takedown
from app.utils.filename import get_safe_storage_filename

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session

    from app.models.live_session import LiveSession
    from app.models.media import MediaFile

logger = logging.getLogger(__name__)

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


def _recoverable(row: LiveSession, media: MediaFile) -> bool:
    return recording_state.recoverable(
        str(row.state), str(media.storage_path or ""), str(media.uuid), row.archive, media.status
    )


def prepare(db: Session, user_id: int, session_uuid: str, filename: str) -> Target:
    """Refuse a session that cannot be recovered, and name the object the backup will be.

    Raises:
        SessionNotFoundError: Not the caller's session (also for a stranger's: no oracle).
        SessionStateError: Nothing was recorded yet (``minted``), it already has a recording,
            or it was recovered.
        FileUnderTakedownError: The session's file is under takedown (409).
    """
    row = q.get_owned_session(db, user_id, session_uuid)
    if row is None:
        raise SessionNotFoundError("Live session not found.")
    media = q.get_file(db, int(row.media_file_id))
    # The backup would replace a quarantined file's recording and transcript (D-046).
    refuse_if_under_takedown(media)
    if not _recoverable(row, media):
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
    """Give an ended session the backup as its recording and start the batch pass.

    The session either has no recording, or has the engine's own that is incomplete; the check
    is made again under the file's row lock.
    """
    media = q.get_file_for_update(db, file_id)
    if row.state not in recording_state.FINISHED_STATES or not _recoverable(row, media):
        db.commit()
        return False
    before = q.RecordingBefore(
        end_reason=row.end_reason,
        storage_path=str(media.storage_path or ""),
        file_size=int(media.file_size or 0),
        content_type=str(media.content_type or ""),
        last_error_message=media.last_error_message,
        error_category=media.error_category,
    )
    media.storage_path = ended.object_key
    media.file_size = ended.size_bytes
    media.content_type = ended.content_type
    media.last_error_message = None
    media.error_category = None
    previous, file_uuid, session_id = str(row.state), str(media.uuid), int(row.id)
    unavailable = is_unavailable(media)  # read under the row lock, after the bytes moved
    row.state = "recovered"
    row.end_reason = REASON
    db.commit()
    # Taken down or trashed while the backup's bytes moved: tagged, PENDING, started on the
    # release or the restore (``takedown.held_content``), never transcribed now.
    if unavailable and hold_stored_content(db, file_id):
        return True
    try:
        dispatch(file_uuid)
    except Exception:
        # Boundary: undo, so the user can post the backup again.
        db.rollback()
        q.revert_attached(db, session_id, file_id, previous, before)
        db.commit()
        raise
    return True
