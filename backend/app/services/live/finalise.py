"""End a live session: save its draft, hand the recording to batch (issue #69).

``finalise_session`` is idempotent on the session. The row is locked ``FOR UPDATE`` and moved to
``ended`` in a transaction of its own, so two ``SessionEnded`` calls for one session run one after
the other and the second finds the session over and does nothing. The draft and the hand-off
come after that claim (the pipeline reads the file in its own transaction); if either fails the
claim is undone, so the engine's retry of ``SessionEnded`` runs the end again. The draft's save
replaces any segments a failed first attempt left.

Two steps live above this layer (``app.tasks`` writes transcripts and starts the pipeline), so
the caller passes them in as :class:`Ports` instead of this module importing upward.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from typing import TYPE_CHECKING
from typing import Any

from app.models.live_session import CONTROL_STATES
from app.services.live import checkpoints
from app.services.live import draft as draft_mod
from app.services.live import session_queries as q

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.models.live_session import LiveSession

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SessionEnd:
    """What the engine reports in ``SessionEnded``."""

    reason: str
    duration_s: float
    object_key: str
    size_bytes: int
    sha256: str
    archive_complete: bool
    #: Segments since the last stored checkpoint, or from the first relabelled one on (they then
    #: replace the stored ones from that start, :func:`draft.merge_tail`).
    tail: tuple[draft_mod.DraftSegment, ...]
    asr_provider: str
    asr_model: str
    content_type: str = "audio/wav"


@dataclass(frozen=True)
class Ports:
    """The two writers above this layer.

    Attributes:
        save_draft: Saves a draft result for a file through the pipeline's transcript writers
            (speaker rows, segments, file status) and commits.
        dispatch: Starts the batch pipeline for a file uuid; returns its task id.
    """

    save_draft: Callable[[Session, LiveSession, dict[str, Any], SessionEnd], None]
    dispatch: Callable[[str], str]


def finalise_session(
    db: Session,
    session: LiveSession,
    ended: SessionEnd,
    ports: Ports,
    final_state: str = "ended",
) -> bool:
    """Save the draft, record the end and dispatch the batch pass, once.

    Args:
        db: The caller's session; this function commits.
        session: The session named by the engine's token.
        ended: What the engine reported.
        ports: The transcript writer and the dispatcher.
        final_state: ``ended`` when the engine reported the end, ``abandoned`` when the sweeper
            closed a session the engine stopped talking about.

    Returns:
        ``True`` when this call ended the session, ``False`` when it was already over.
    """
    locked = q.lock_session_by_uuid(db, session.uuid)
    if locked is None or locked.state not in CONTROL_STATES:
        db.commit()  # nothing changed; ends the transaction and so releases the row lock
        return False
    q.mark_ended(db, locked, ended.reason, datetime.now(UTC), final_state)
    session_uuid, session_id, file_id = locked.uuid, int(locked.id), int(locked.media_file_id)
    language = None if locked.language == "auto" else locked.language
    # The claim is committed first: the transcript writer commits too, which would release the
    # row lock mid-way, and a second SessionEnded must already see the session as ended.
    db.commit()
    try:
        file_uuid = _store_recording(db, file_id, ended)
        q.store_archive(db, session_id, ended.object_key, ended.size_bytes, ended.sha256)
        segments = draft_mod.merge_tail(checkpoints.stored_segments(db, session_id), ended.tail)
        ports.save_draft(db, locked, draft_mod.build_draft(segments, language=language), ended)
        q.delete_checkpoints(db, session_id)
        db.commit()
        if ended.object_key:
            ports.dispatch(file_uuid)
        else:
            logger.warning("Live session %s ended without an archive; no batch pass", session_uuid)
    except Exception:
        # Boundary: undo the claim so the engine's retry of SessionEnded runs the end again.
        db.rollback()
        q.reopen_for_retry(db, session_uuid, final_state)
        db.commit()
        raise
    return True


def _store_recording(db: Session, file_id: int, ended: SessionEnd) -> str:
    """Point the file at the archive and record its length; returns the file's public id."""
    media_file = q.get_file_for_update(db, file_id)
    if ended.object_key:
        media_file.storage_path = ended.object_key
        media_file.file_size = ended.size_bytes
        media_file.content_type = ended.content_type
    media_file.duration = ended.duration_s
    db.flush()
    return str(media_file.uuid)
