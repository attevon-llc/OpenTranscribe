"""The three writers a finished live session needs from above the service layer (issue #69).

``services/live/finalise.py`` may not import ``app.tasks`` (a service never reaches up), so it
takes these as :class:`~app.services.live.finalise.Ports`. Both callers of ``finalise_session``
build on :data:`PORTS`: the ``SessionEnded`` handler of ``app.internal_rpc`` and the sweeper task.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from typing import Any

from app.services.live import finalise

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.models.live_session import LiveSession


def save_draft(
    db: Session, session: LiveSession, draft: dict[str, Any], ended: finalise.SessionEnd
) -> None:
    """Save the draft through the transcript writers the batch pipeline uses (no second writer).

    The speaker rows are the generic ``SPEAKER_XX`` ones with no profile: ``create_or_get_speaker``
    links nothing, and no live suggestion is read here.
    """
    from app.tasks.transcription.speaker_processor import create_speaker_mapping
    from app.tasks.transcription.speaker_processor import extract_unique_speakers
    from app.tasks.transcription.speaker_processor import process_segments_with_speakers
    from app.tasks.transcription.storage import save_transcript_segments
    from app.tasks.transcription.storage import update_media_file_transcription_status

    file_id, user_id = int(session.media_file_id), int(session.user_id)
    segments = draft["segments"]
    mapping = create_speaker_mapping(db, user_id, file_id, extract_unique_speakers(segments))
    processed = process_segments_with_speakers(segments, mapping)
    save_transcript_segments(db, file_id, processed)
    update_media_file_transcription_status(
        db,
        file_id,
        processed,
        draft["language"],
        asr_provider=ended.asr_provider,
        asr_model=ended.asr_model or None,
    )


def discard_file(db: Session, file_id: int) -> bool:
    """Remove a session's empty file through the one canonical destroy; ``True`` when it is gone."""
    from app.services.files.file_cleanup_service import purge_media_file
    from app.services.files.file_route_queries import get_file_by_id

    media = get_file_by_id(db, file_id)
    if media is None:
        return True
    return bool(purge_media_file(db, media).get("deleted"))


def _dispatch(file_uuid: str) -> str:
    from app.tasks.transcription.dispatch import dispatch_transcription_pipeline

    return dispatch_transcription_pipeline(file_uuid)


def notify_assembly_failed(user_id: int, file_id: int, message: str) -> None:
    """Tell the owner the live recording could not be assembled (the pipeline's failure toast)."""
    from app.services.notifications.transcription_notifications import send_error_notification

    send_error_notification(user_id, file_id, message)


def _assemble(session_uuid: str) -> str:
    from app.tasks.live.live_assembly import assemble_live_archive

    return str(assemble_live_archive.delay(session_uuid).id)


PORTS = finalise.Ports(save_draft=save_draft, dispatch=_dispatch, assemble=_assemble)
