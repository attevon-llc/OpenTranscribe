"""End a live session: save its draft, hand the recording to batch (issue #69).

``finalise_session`` is idempotent on the session. The row is locked ``FOR UPDATE`` and moved to
``ended`` in a transaction of its own, so two ``SessionEnded`` calls for one session run one after
the other and the second finds the session over and does nothing. The draft and the hand-off
come after that claim (the pipeline reads the file in its own transaction); if either fails the
claim is undone, so the engine's retry of ``SessionEnded`` runs the end again. The draft's save
replaces any segments a failed first attempt left.

A segmented archive (``SessionEnd.report``) is not an object yet: the engine only wrote parts. The
end then stores the engine's report and dispatches ``live.assemble_archive``, which writes the
recording, points the file at it and starts the batch pass. An archive the caller already holds
as one object (the browser's backup, a legacy engine's multipart upload) starts the batch pass
here.

Three steps live above this layer (``app.tasks`` writes transcripts, starts the pipeline and
queues the assembly), so the caller passes them in as :class:`Ports` instead of this module
importing upward.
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
from app.services.files.file_availability import is_unavailable
from app.services.live import checkpoints
from app.services.live import draft as draft_mod
from app.services.live import session_queries as q

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.models.live_session import LiveSession
    from app.services.live.archive_assembly import EngineReport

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
    #: The engine's report of a segmented archive; ``None`` when ``object_key`` is the recording.
    report: EngineReport | None = None


@dataclass(frozen=True)
class Ports:
    """The three writers above this layer.

    Attributes:
        save_draft: Saves a draft result for a file through the pipeline's transcript writers
            (speaker rows, segments, file status) and commits.
        dispatch: Starts the batch pipeline for a file uuid; returns its task id.
        assemble: Queues the assembly of a session's segments (by session uuid); returns its
            task id.
    """

    save_draft: Callable[[Session, LiveSession, dict[str, Any], SessionEnd], None]
    dispatch: Callable[[str], str]
    assemble: Callable[[str], str]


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
        file_uuid, unavailable = _store_recording(db, file_id, ended)
        if ended.report is not None:
            q.store_segments_report(db, session_id, ended.report.as_json())
        else:
            q.store_archive(db, session_id, ended.object_key, ended.size_bytes, ended.sha256)
        segments = draft_mod.merge_tail(checkpoints.stored_segments(db, session_id), ended.tail)
        ports.save_draft(db, locked, draft_mod.build_draft(segments, language=language), ended)
        q.delete_checkpoints(db, session_id)
        db.commit()
        if not (unavailable and _held_back(db, file_id, ended)):
            _hand_off(ports, ended, session_uuid, file_uuid)
    except Exception:
        # Boundary: undo the claim so the engine's retry of SessionEnded runs the end again.
        db.rollback()
        q.reopen_for_retry(db, session_uuid, final_state)
        db.commit()
        raise
    return True


def _held_back(db: Session, file_id: int, ended: SessionEnd) -> bool:
    """Whether a whole archive the engine wrote is held back for an unavailable file.

    Its file is under takedown or in the trash (D-046, owner ruling 2026-12-21). No batch pass starts; the release or the restore starts it, and a takedown's object is
    tagged now (``takedown.held_content``). A segmented archive is not an object yet, and its
    assembly holds an unavailable file itself.
    """
    if ended.report is not None or not ended.object_key:
        return False
    from app.services.takedown.held_content import hold_stored_content

    return hold_stored_content(db, file_id)


def _hand_off(ports: Ports, ended: SessionEnd, session_uuid: Any, file_uuid: str) -> None:
    """Queue what turns the session's audio into a transcript, or say there is none."""
    if ended.report is not None and ended.report.recorded_audio:
        ports.assemble(str(session_uuid))
    elif ended.report is None and ended.object_key:
        ports.dispatch(file_uuid)
    else:
        logger.warning("Live session %s ended without an archive; no batch pass", session_uuid)


def _store_recording(db: Session, file_id: int, ended: SessionEnd) -> tuple[str, bool]:
    """Point the file at a whole archive and record its length.

    A segmented archive has no object yet: the assembly writes the path, size and type.

    Returns:
        The file's public id, and whether it is under takedown or in the trash (read under
        the row lock; a takedown that commits later is refused by the dispatcher, and the
        engine's retry of ``SessionEnded`` then holds the archive back).
    """
    media_file = q.get_file_for_update(db, file_id)
    if ended.object_key:
        media_file.storage_path = ended.object_key
        media_file.file_size = ended.size_bytes
        media_file.content_type = ended.content_type
    media_file.duration = ended.duration_s
    db.flush()
    return str(media_file.uuid), is_unavailable(media_file)
