"""``LiveControlService.SessionEnded``: the engine reports that a live session is over.

The servicer (the internal-rpc lane) has checked the internal secret and the live token and
holds the session row; :func:`handle_session_ended` is what it calls. The transcript writer and the
pipeline dispatch live in ``app.tasks.live.live_handoff``, above the service layer.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING
from typing import Any

from app.db.session_utils import session_scope
from app.engine_client._gen import engine_pb2 as pb
from app.services.live import archive_recovery
from app.services.live import checkpoints
from app.services.live import finalise
from app.services.live import session_queries as q
from app.services.live import sweeper
from app.services.live.archive_assembly import EngineReport
from app.services.live.draft import DraftSegment
from app.services.live.draft import DraftWord
from app.services.live.heartbeat import REASON_REVOKED
from app.tasks.live.live_handoff import PORTS
from app.tasks.live.live_handoff import discard_file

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


def _report_from_proto(request: pb.SessionEndedRequest) -> EngineReport:
    return EngineReport(
        total_samples=request.total_samples,
        segments=request.segments,
        pcm_sha256=request.pcm_sha256,
        holes=tuple((h.first_sample, h.samples) for h in request.holes),
        complete=request.archive_complete,
    )


def session_end_from_proto(request: pb.SessionEndedRequest) -> finalise.SessionEnd:
    """What ``SessionEnded`` carries, as the finalise step reads it.

    The segments layout names no object (the parts are assembled afterwards, holes included, so
    an incomplete archive is still assembled). ``ARCHIVE_LAYOUT_UNSPECIFIED`` is an engine that
    predates the layouts and reads as the legacy multipart upload; one that is not complete is
    not an object the pipeline can read (the upload was never completed), so it is reported as no
    archive until the sweeper completes or aborts it. A revoked session keeps no archive.
    """
    if request.reason == REASON_REVOKED:
        return _session_end(request)
    if request.archive_layout == pb.ARCHIVE_LAYOUT_SEGMENTS:
        return _session_end(request, report=_report_from_proto(request))
    # Removed in the release after v0.8.0: the legacy multipart layout (rolling upgrade only).
    if request.object_key and not request.archive_complete:
        logger.warning("Live archive %s is incomplete; no batch pass yet", request.object_key)
    if not request.archive_complete:
        return _session_end(request)
    return _session_end(
        request,
        object_key=request.object_key,
        size_bytes=request.bytes,
        sha256=request.sha256,
    )


def _session_end(
    request: pb.SessionEndedRequest,
    *,
    object_key: str = "",
    size_bytes: int = 0,
    sha256: str = "",
    report: EngineReport | None = None,
) -> finalise.SessionEnd:
    return finalise.SessionEnd(
        reason=request.reason,
        duration_s=request.duration_s,
        object_key=object_key,
        size_bytes=size_bytes,
        sha256=sha256,
        archive_complete=request.archive_complete,
        tail=segments_from_proto(request.tail_live_segments),
        asr_provider=request.provenance.asr_provider or "ot-engine",
        asr_model=request.provenance.asr_model,
        report=report,
    )


def _refused_before_open(session: LiveSession, request: pb.SessionEndedRequest) -> bool:
    """The engine refused the session before it opened: nothing was recorded or written.

    An opened session has a heartbeat or a checkpoint behind it, which moves it out of ``minted``.
    """
    return (
        session.state == "minted"
        and request.archive_layout == pb.ARCHIVE_LAYOUT_UNSPECIFIED
        and not request.object_key
        and not request.tail_live_segments
    )


def handle_session_ended(
    db: Session, session: LiveSession, request: pb.SessionEndedRequest
) -> bool:
    """Finalise the session the engine reports over; a repeated call changes nothing.

    A revoked session's parts (and any object) are discarded after its end is committed: the
    engine cannot delete (it may only ``PutObject``), and a revoked session must leave no audio.

    A session the engine refused before it opened (a language it cannot serve, no free slot) is
    discarded with its empty file at once, so it no longer holds the user's session cap until the
    ``minted`` sweep.

    Returns:
        ``True`` when this call ended the session.
    """
    if _refused_before_open(session, request):
        return sweeper.discard_unopened(session_scope, discard_file, session.uuid)
    ended = session_end_from_proto(request)
    file_uuid = str(
        q.file_uuid_of(db, int(session.media_file_id))
    )  # finalise ends this transaction
    done = finalise.finalise_session(db, session, ended, PORTS)
    if request.reason == REASON_REVOKED:
        archive_recovery.discard_engine_archive(file_uuid)
    return done
