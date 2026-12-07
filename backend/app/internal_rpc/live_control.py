"""``LiveControlService.SessionEnded``: the engine reports that a live session is over.

The servicer (the internal-rpc lane) has checked the internal secret and the live token and
holds the session row; :func:`handle_session_ended` is what it calls. The transcript writer and the
pipeline dispatch live in ``app.tasks.live_handoff``, above the service layer.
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
from app.tasks.live_handoff import PORTS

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


def handle_session_ended(
    db: Session, session: LiveSession, request: pb.SessionEndedRequest
) -> bool:
    """Finalise the session the engine reports over; a repeated call changes nothing.

    Returns:
        ``True`` when this call ended the session.
    """
    return finalise.finalise_session(db, session, session_end_from_proto(request), PORTS)
