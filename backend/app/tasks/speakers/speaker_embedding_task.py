"""
Speaker embedding extraction task.

Handles voice embedding extraction after transcription completes (routed to
the CPU queue: the vectors come from ``ot-engine`` ``Embed``, which reads the stored
recording itself, so this worker loads no model and stages no audio).
Embedding updates when segments are manually reassigned to different speakers
live in ``speaker_embedding_reassignment_task``.
"""

from __future__ import annotations

import contextlib
import logging
from typing import TYPE_CHECKING
from typing import Any

from app.core.celery import celery_app
from app.core.queues import GPUPriority
from app.core.task_policy import TransientTask
from app.db.session_utils import session_scope
from app.engine_client.errors import EngineError
from app.models.media import TranscriptSegment
from app.models.speaker import Speaker
from app.services.engine_roles.backoff import DEFAULT_POLICY
from app.services.engine_roles.roles import EngineRole
from app.services.engine_roles.unavailable import RoleUnavailable
from app.services.engine_roles.unavailable import role_unavailable
from app.services.engine_roles.waiting import WaitingState
from app.services.engine_roles.waiting import mark_waiting
from app.services.engine_roles.waiting import waiting_message
from app.services.files.file_provenance import record_stage
from app.services.files.file_provenance import voiceprint_facts
from app.services.opensearch_service import speaker_space
from app.services.opensearch_service.client import OpenSearchUnavailableError
from app.services.privacy.gates import voiceprints_allowed
from app.utils import benchmark_timing

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


def _set_task_progress(task_id: str, progress: float) -> None:
    """Stamp task progress in its own sub-millisecond transaction.

    Deliberately a separate scope: the progress marks bracket the slow audio /
    model phase, which must run with no transaction open.
    """
    from app.services.jobs.task_status import update_task_status

    with session_scope() as db:
        update_task_status(db, task_id, "in_progress", progress=progress)


def _close_pipeline_task(pipeline_task_id: str | None, *, error: str | None = None) -> None:
    """Close the TRANSCRIPTION task this embedding run was delegated from.

    ``transcription/postprocess.py`` deliberately leaves the transcription task at
    ``in_progress / progress=0.90`` on the cloud-ASR + provider-diarization path
    and delegates the terminus here. That delegation was only ever honoured for
    the *notification*: ``pipeline_task_id`` was read for metering and benchmark
    marks and nothing else, so the task ROW stayed at 90% forever. The
    notification panel reads its percentage from that row, which is why a fully
    processed file sat at "Processing speaker identification - 90%".

    Every terminal path of the task below must call this, including the early
    "no segments" return and the exception handler - an errored run that leaves
    the row parked is the same bug wearing a different hat.

    Never raises: failing to close a bookkeeping row must not fail the run.
    """
    if not pipeline_task_id:
        return

    from app.services.jobs.task_status import update_task_status

    with contextlib.suppress(Exception), session_scope() as db:
        if error:
            update_task_status(db, pipeline_task_id, "failed", error_message=error, completed=True)
        else:
            update_task_status(db, pipeline_task_id, "completed", progress=1.0, completed=True)


def _load_speaker_embedding_inputs(file_uuid: str, task_id: str) -> dict:
    """Phase 1 — read everything the extraction phase needs, then close the session.

    Returns plain data only (no ORM instances): an ORM instance that escapes the
    session lazy-loads on first attribute touch, which would silently reopen a
    transaction inside the slow phase and reintroduce the leak this split exists
    to remove.
    """
    from app.services.access.uuid_helpers import get_file_by_uuid
    from app.services.jobs.task_status import create_task_record
    from app.services.jobs.task_status import update_task_status

    with session_scope() as db:
        media_file = get_file_by_uuid(db, file_uuid)
        if not media_file:
            raise ValueError(f"Media file with UUID {file_uuid} not found")

        file_id = int(media_file.id)
        user_id = int(media_file.user_id)
        storage_path = str(media_file.storage_path)
        content_type = str(media_file.content_type)
        filename = str(media_file.filename)
        audio_stream_index = media_file.audio_stream_index

        create_task_record(db, task_id, user_id, file_id, "speaker_embedding")
        update_task_status(db, task_id, "in_progress", progress=0.1)

        # Column-only select + explicit outer join: the previous full-entity
        # query plus a per-row ``seg.speaker`` lazy load kept ``transcript_segment``
        # under ACCESS SHARE for the whole task.
        segment_rows = (
            db.query(
                TranscriptSegment.start_time,
                TranscriptSegment.end_time,
                TranscriptSegment.text,
                TranscriptSegment.speaker_id,
                Speaker.name,
            )
            .outerjoin(Speaker, Speaker.id == TranscriptSegment.speaker_id)
            .filter(TranscriptSegment.media_file_id == file_id)
            .order_by(
                TranscriptSegment.start_time,
                TranscriptSegment.end_time,
                TranscriptSegment.id,
            )
            .all()
        )

    processed_segments = [
        {
            "start": start_time,
            "end": end_time,
            "text": text,
            "speaker": speaker_name if speaker_id is not None else "SPEAKER_00",
            "speaker_id": speaker_id,
        }
        for start_time, end_time, text, speaker_id, speaker_name in segment_rows
    ]

    return {
        "file_id": file_id,
        "user_id": user_id,
        "storage_path": storage_path,
        "content_type": content_type,
        "filename": filename,
        "audio_stream_index": audio_stream_index,
        "processed_segments": processed_segments,
    }


def _extract_aggregated_embeddings(inputs: dict) -> dict:
    """Phase 2 — the voiceprint extractor (``ot-engine`` ``Embed``). **No DB session is open.**

    Goes through the voiceprint stage's one interface (``services/voiceprint_extractor``): the
    file's object key plus speaker turns in, one L2-normalised vector per speaker out. The
    engine reads the object itself, so nothing is downloaded or transcoded here. Turns are
    keyed by the speaker's DB id, so the result maps straight back onto this file's speakers
    whatever produced the turns.

    Raises:
        EngineError: The engine refused or failed the call.
    """
    import numpy as np

    from app.core.config import settings
    from app.services.speakers.voiceprint_extractor import AudioSource
    from app.services.speakers.voiceprint_extractor import SpeakerTurn
    from app.services.speakers.voiceprint_extractor import get_voiceprint_extractor

    turns = [
        SpeakerTurn(speaker=str(seg["speaker_id"]), start=seg["start"], end=seg["end"])
        for seg in inputs["processed_segments"]
        if seg["speaker_id"] is not None
    ]
    source = AudioSource(
        bucket=settings.MEDIA_BUCKET_NAME,
        key=inputs["storage_path"],
        audio_stream_index=inputs.get("audio_stream_index"),
    )
    voiceprints = get_voiceprint_extractor().extract(source, turns)
    inputs["voiceprint_facts"] = voiceprint_facts(voiceprints)
    inputs["embedding_fingerprint"] = voiceprints.fingerprint
    logger.info(
        "Voiceprints for file %s: %d speakers, %d-d (%s)",
        inputs["file_id"],
        len(voiceprints.vectors),
        voiceprints.dims,
        voiceprints.model,
    )
    return {int(label): np.asarray(vector) for label, vector in voiceprints.vectors.items()}


def _match_and_finalize_embeddings(
    inputs: dict,
    task_id: str,
    aggregated_embeddings: dict,
    pipeline_task_id: str | None,
    closes_pipeline: bool,
) -> int:
    """Phase 3 — profile matching and task completion, in a short write session.

    ``closes_pipeline`` says whether this stage is the run's completion terminus. It is
    when ``finalize_transcription`` deferred completion here (``inline_asr`` /
    ``parallel_cloud``): the parent transcription task is completed and metered exactly
    once, here. It is not after a post stage: ``rediarize_task`` already completed and
    metered the run, so this stage only matches.
    """
    from app.services.access.permission_service import PermissionService
    from app.services.jobs.task_status import update_task_status
    from app.services.speaker_matching.speaker_matching_service import SpeakerMatchingService

    file_id = inputs["file_id"]
    user_id = inputs["user_id"]

    with session_scope() as db:
        accessible_ids = PermissionService.get_accessible_profile_ids_for_file(db, user_id, file_id)

        # ``embedding_service=None`` because the embeddings arrive already
        # aggregated and normalized from phase 2 — the matching service's only
        # use for it on this path is that aggregation.
        matching_service = SpeakerMatchingService(db)
        fingerprint = inputs.get("embedding_fingerprint")
        matching_service.model_revision = fingerprint.model_revision if fingerprint else None
        logger.info(
            f"Starting speaker matching for {len(aggregated_embeddings)} speakers in file {file_id}"
        )
        speaker_results = matching_service.process_speaker_embeddings_native(
            media_file_id=file_id,
            user_id=user_id,
            native_embeddings=aggregated_embeddings,
            accessible_profile_ids=accessible_ids,
        )
        logger.info(
            f"Speaker matching completed: {len(speaker_results) if speaker_results else 0} results"
        )

        if aggregated_embeddings and inputs.get("voiceprint_facts"):
            record_stage(db, file_id, "voiceprints", **inputs["voiceprint_facts"])
        update_task_status(db, task_id, "in_progress", progress=0.9)
        update_task_status(db, task_id, "completed", progress=1.0, completed=True)

        if closes_pipeline:
            _complete_and_meter_parent(db, file_id, task_id, pipeline_task_id)

    return len(speaker_results) if speaker_results else 0


def _complete_and_meter_parent(
    db: Session, file_id: int, task_id: str, pipeline_task_id: str | None
) -> None:
    """Complete the parent transcription task this stage was delegated, and meter it once.

    A still-in_progress parent means ``finalize_transcription`` deferred completion to us,
    so THIS task is that run's completion terminus. ``run_id`` is the stable app-level
    pipeline task id threaded in by ``finalize_transcription`` (never this task's transient
    celery request id), matching how ``finalize_transcription``/``rediarize_task`` meter.
    """
    from app.models.media import Task as TaskModel

    parent_task = (
        db.query(TaskModel)
        .filter(
            TaskModel.media_file_id == file_id,
            TaskModel.task_type == "transcription",
            TaskModel.status == "in_progress",
        )
        .first()
    )
    if not parent_task:
        return
    parent_task.status = "completed"
    parent_task.progress = 1.0
    db.commit()

    from app.tasks.diarization.rediarize_task import _resolve_asr_provider
    from app.tasks.transcription.postprocess import _fire_completion_metering

    _fire_completion_metering(
        db,
        file_id=file_id,
        run_id=pipeline_task_id or task_id,
        provider=_resolve_asr_provider(db, file_id),
        success=True,
    )


def _skip_stage(
    file_uuid: str,
    task_id: str,
    inputs: dict,
    pipeline_task_id: str | None,
    closes_pipeline: bool,
    reason: str = "voiceprints_disabled_by_policy",
) -> dict:
    """Finish the voiceprint stage without storing anything (policy forbids it, or the
    vectors came from another model than ``speakers_v5`` holds).

    Does what the normal tail does that is not about voiceprints: completes this task row,
    completes and meters the parent run when this stage is its terminus, tells the user, and
    releases the temp audio. Reports ``skipped``, never ``success``.
    """
    from app.services.jobs.task_status import update_task_status
    from app.services.storage.minio_service import cleanup_temp_audio

    file_id = inputs["file_id"]
    logger.info("Voiceprint stage for file %s skipped: %s", file_id, reason)
    with session_scope() as db:
        update_task_status(db, task_id, "completed", progress=1.0, completed=True)
        if closes_pipeline:
            _complete_and_meter_parent(db, file_id, task_id, pipeline_task_id)
    try:
        from app.services.notifications.transcription_notifications import (
            send_completion_notification,
        )

        send_completion_notification(inputs["user_id"], file_id)
    except Exception as notify_err:  # best-effort: a failed notice must not fail the stage
        logger.warning(f"Failed to send completion notification: {notify_err}", exc_info=True)
    with contextlib.suppress(Exception):
        cleanup_temp_audio(file_uuid)
    _close_pipeline_task(pipeline_task_id if closes_pipeline else None)
    return {"status": "skipped", "reason": reason}


#: First retry delay after the voiceprint index could not answer; doubles per attempt.
_INDEX_RETRY_COUNTDOWN_S = 30


@celery_app.task(
    bind=True,
    name="extract_speaker_embeddings",
    base=TransientTask,
    priority=GPUPriority.NEAR_REALTIME,
    max_retries=3,
)
def extract_speaker_embeddings_task(
    self: Any,
    file_uuid: str,
    pipeline_task_id: str | None = None,
    closes_pipeline: bool = True,
) -> dict[str, Any]:
    """The voiceprint stage: per-speaker vectors for a saved transcript, then matching.

    Runs after ANY speaker detection that did not already hand back vectors (a cloud
    transcription vendor, pyannote.ai, or this server's engine when it returned none), on
    the ``cpu`` queue. The vectors come from the one extractor interface
    (``services/voiceprint_extractor``); matching, storage and clustering do not know which
    implementation produced them.

    Runs in three phases, and the split is load-bearing. Previously the whole body sat
    inside a single ``session_scope``: on a large file that was tens of minutes of Postgres
    backend sitting ``idle in transaction`` holding ACCESS SHARE on ``transcript_segment``
    (queueing every Alembic upgrade, pinning the vacuum horizon, holding a pool
    connection). Now: (1) a short read session returning plain data, (2) audio + model work
    with **no** session held, (3) a short write session for matching and task completion.

    Args:
        file_uuid: UUID of the MediaFile.
        pipeline_task_id: The transcription run this stage belongs to (timing markers, and
            the task it closes when ``closes_pipeline``).
        closes_pipeline: Whether this stage is the run's completion terminus (completes and
            meters the parent task). False after a post stage, which already did both.
    """
    from app.services.jobs.task_status import update_task_status
    from app.services.storage.minio_service import cleanup_temp_audio

    task_id = self.request.id
    benchmark_timing.mark(pipeline_task_id, "speaker_upsert_start")
    close_id = pipeline_task_id if closes_pipeline else None

    try:
        # Phase 1 — read (DB only, short).
        inputs = _load_speaker_embedding_inputs(file_uuid, task_id)

        if not inputs["processed_segments"]:
            logger.warning(f"No transcript segments found for file {inputs['file_id']}")
            with session_scope() as db:
                update_task_status(db, task_id, "completed", progress=1.0, completed=True)
            _close_pipeline_task(close_id)
            return {"status": "skipped", "message": "No segments to process"}

        if not voiceprints_allowed(inputs["file_id"]):
            # Dispatched before the switch flipped (or by a path that does not consult the
            # plan). Nothing is extracted, matched or stored, but the run still completes:
            # this stage may be its terminus.
            return _skip_stage(file_uuid, task_id, inputs, pipeline_task_id, closes_pipeline)

        _set_task_progress(task_id, 0.2)

        # Phase 2 — the engine extractor. NO DB session is held here.
        aggregated_embeddings = _extract_aggregated_embeddings(inputs)
        _set_task_progress(task_id, 0.6)
        fingerprint = inputs.get("embedding_fingerprint")
        if fingerprint is not None and speaker_space.refuses(
            fingerprint.model_revision, what=f"the voiceprints of file {inputs['file_id']}"
        ):
            return _skip_stage(
                file_uuid,
                task_id,
                inputs,
                pipeline_task_id,
                closes_pipeline,
                reason="embedding_model_mismatch",
            )

        # Phase 3 — write (DB only, short).
        speakers_processed = _match_and_finalize_embeddings(
            inputs, task_id, aggregated_embeddings, pipeline_task_id, closes_pipeline
        )

        # Send completion notification so frontend updates with speaker labels
        try:
            from app.services.notifications.transcription_notifications import (
                send_completion_notification,
            )

            send_completion_notification(inputs["user_id"], inputs["file_id"])
        except Exception as notify_err:  # best-effort: a failed notice must not fail the stage
            logger.warning(f"Failed to send completion notification: {notify_err}", exc_info=True)

        benchmark_timing.mark(pipeline_task_id, "speaker_upsert_end")
        # We were the deferred consumer of the temp WAV — clean it up
        # now that we're done. No-op if postprocess already cleaned it.
        try:
            cleanup_temp_audio(file_uuid)
        except OSError as cleanup_err:
            logger.warning(
                f"Temp audio cleanup after embedding extraction failed: {cleanup_err}",
                exc_info=True,
            )
        _close_pipeline_task(close_id)
        return {
            "status": "success",
            "file_id": inputs["file_id"],
            "speakers_processed": speakers_processed,
        }

    except OpenSearchUnavailableError as e:
        # The speaker whose lookup failed was not recorded as a new voice; a failed task
        # would leave it (and those after it) unmatched for good, so wait for the index.
        if self.request.retries < self.max_retries:
            countdown = _INDEX_RETRY_COUNTDOWN_S * 2**self.request.retries
            logger.warning(f"Voiceprint index unavailable for {file_uuid}; retry in {countdown}s")
            raise self.retry(exc=e, countdown=countdown) from e
        logger.error(f"Error in speaker embedding task for {file_uuid}: {e!s}", exc_info=True)
        return _fail_embedding_task(file_uuid, task_id, pipeline_task_id, close_id, e)
    except EngineError as e:
        # The engine's own text can quote the object key: only its status is kept.
        unavailable = role_unavailable(e, EngineRole.VOICEPRINT_EMBED)
        if unavailable is not None:
            return _wait_for_voiceprint_engine(
                self, file_uuid, task_id, pipeline_task_id, close_id, unavailable, e
            )
        logger.error("Voiceprint engine call for %s failed (%s)", file_uuid, e.status)
        failure = RuntimeError(f"voiceprint engine call failed ({e.status or 'unknown'})")
        return _fail_embedding_task(file_uuid, task_id, pipeline_task_id, close_id, failure)
    except Exception as e:
        logger.error(f"Error in speaker embedding task for {file_uuid}: {e!s}", exc_info=True)
        return _fail_embedding_task(file_uuid, task_id, pipeline_task_id, close_id, e)


def _wait_for_voiceprint_engine(
    task: Any,
    file_uuid: str,
    task_id: str,
    pipeline_task_id: str | None,
    close_id: str | None,
    unavailable: RoleUnavailable,
    e: EngineError,
) -> dict:
    """The engine cannot embed voices now: bounded retries, then park the stage as waiting.

    Busy, draining, unloaded or past its deadline all mean "the role is not serving", never
    "this file is bad". Retries follow ``engine_roles.backoff.DEFAULT_POLICY`` (full jitter,
    ``Retry-After`` honoured). Once spent, the stage row waits for ``embed.windows`` and
    ``system.health_check`` re-queues it when the role is ready; the transcription run is
    closed as completed meanwhile (its transcript is saved, only the voiceprints are late).
    The engine reads the media object itself, so the re-run needs no temp audio.
    """
    from app.services.jobs.task_status import update_task_status
    from app.services.storage.minio_service import cleanup_temp_audio

    attempt = int(task.request.retries)
    state = WaitingState(unavailable.role, unavailable.reason)
    if DEFAULT_POLICY.can_retry(attempt):
        countdown = DEFAULT_POLICY.delay(attempt, unavailable.retry_after_s)
        logger.warning(
            f"Voiceprint engine {e.status} for {file_uuid}; retry "
            f"{attempt + 1}/{DEFAULT_POLICY.max_retries} in {countdown}s"
        )
        with contextlib.suppress(Exception), session_scope() as db:
            update_task_status(db, task_id, "pending", error_message=waiting_message(state))
        raise task.retry(exc=e, countdown=countdown, max_retries=DEFAULT_POLICY.max_retries) from e
    with session_scope() as db:
        mark_waiting(db, task_id, unavailable)
    benchmark_timing.mark(pipeline_task_id, "speaker_upsert_end")
    try:
        cleanup_temp_audio(file_uuid)
    except OSError as cleanup_err:
        logger.warning(f"Temp audio cleanup while waiting failed: {cleanup_err}", exc_info=True)
    _close_pipeline_task(close_id)
    return {"status": "waiting", "waiting_for": state.role.value}


def _fail_embedding_task(
    file_uuid: str,
    task_id: str,
    pipeline_task_id: str | None,
    close_id: str | None,
    e: Exception,
) -> dict:
    """Record the voiceprint stage as failed, release its temp WAV and close the run."""
    from app.services.jobs.task_status import update_task_status
    from app.services.storage.minio_service import cleanup_temp_audio

    with contextlib.suppress(Exception), session_scope() as db:
        update_task_status(db, task_id, "failed", error_message=str(e), completed=True)
    benchmark_timing.mark(pipeline_task_id, "speaker_upsert_end")
    try:
        cleanup_temp_audio(file_uuid)
    except OSError as cleanup_err:
        logger.warning(
            f"Temp audio cleanup after embedding error failed: {cleanup_err}", exc_info=True
        )
    _close_pipeline_task(close_id, error=str(e))
    return {"status": "error", "message": str(e)}
