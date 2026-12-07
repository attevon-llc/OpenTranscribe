"""``LiveControlService.SessionEnded``: the engine reports that a live session is over.

The servicer (the internal-rpc lane) has checked the internal secret and the live token and
holds the session row; :func:`handle_session_ended` is what it calls. Transcript writes and the
pipeline dispatch live in ``app.tasks``, above the service layer, so they are wired in here.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING
from typing import Any

from app.engine_client._gen import engine_pb2 as pb
from app.services.live import checkpoints
from app.services.live import finalise
from app.services.live.draft import DraftSegment
from app.services.live.draft import DraftWord

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.models.live_session import LiveSession

logger = logging.getLogger(__name__)


def segments_from_proto(segments: Any) -> tuple[DraftSegment, ...]:
    """The wire ``LiveSegment`` list as draft segments (a missing speaker stays ``None``)."""
    return tuple(
        DraftSegment(
            text=live.segment.text,
            start=live.segment.start_s,
            end=live.segment.end_s,
            speaker=live.speaker if live.HasField("speaker") else None,
            words=tuple(
                DraftWord(w.word, w.start_s, w.end_s, w.probability) for w in live.segment.words
            ),
        )
        for live in segments
    )


def checkpoint_from_proto(request: pb.CheckpointRequest) -> checkpoints.Checkpoint:
    """What a ``Checkpoint`` call carries, with its bounds checked.

    Raises:
        checkpoints.InvalidCheckpointError: A bound of the stored checkpoint is exceeded.
    """
    archive = None
    if request.HasField("archive"):
        archive = {
            "object_key": request.archive.object_key,
            "upload_id": request.archive.upload_id,
            "parts": [
                {"number": p.number, "etag": p.etag, "bytes": p.bytes}
                for p in request.archive.parts
            ],
        }
    checkpoint = checkpoints.Checkpoint(
        seq=request.seq,
        duration_s=request.duration_s,
        segments=segments_from_proto(request.live_segments),
        archive=archive,
    )
    checkpoints.check_bounds(checkpoint)
    return checkpoint


def session_end_from_proto(request: pb.SessionEndedRequest) -> finalise.SessionEnd:
    """What ``SessionEnded`` carries, as the finalise step reads it.

    An archive that is not complete is not an object the pipeline can read (its multipart
    upload was never completed), so it is reported as no archive until the recovery lane
    completes or aborts it.
    """
    if request.object_key and not request.archive_complete:
        logger.warning("Live archive %s is incomplete; no batch pass yet", request.object_key)
    keep = request.archive_complete
    return finalise.SessionEnd(
        reason=request.reason,
        duration_s=request.duration_s,
        object_key=request.object_key if keep else "",
        size_bytes=request.bytes if keep else 0,
        sha256=request.sha256 if keep else "",
        archive_complete=request.archive_complete,
        tail=segments_from_proto(request.tail_live_segments),
        asr_provider=request.provenance.asr_provider or "ot-engine",
        asr_model=request.provenance.asr_model,
    )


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


def _dispatch(file_uuid: str) -> str:
    from app.tasks.transcription.dispatch import dispatch_transcription_pipeline

    return dispatch_transcription_pipeline(file_uuid)


PORTS = finalise.Ports(save_draft=save_draft, dispatch=_dispatch)


def handle_session_ended(
    db: Session, session: LiveSession, request: pb.SessionEndedRequest
) -> bool:
    """Finalise the session the engine reports over; a repeated call changes nothing.

    Returns:
        ``True`` when this call ended the session.
    """
    return finalise.finalise_session(db, session, session_end_from_proto(request), PORTS)
