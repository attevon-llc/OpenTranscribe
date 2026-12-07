"""The cloud transcription task and the shared stage-result save.

``transcription.gpu_transcribe`` (the name predates the engine and is kept so queued
messages and the routing tables stay valid) runs a cloud ASR provider on the ``cloud-asr``
queue. Local GPU transcription is an ``ot-engine`` job (``engine_task.py``); a lightweight
CPU model is ``cpu_task.py``. This module stays the import surface ``dispatch.py``,
``postprocess.py``, ``enrich.py``, ``engine_save.py`` and the Celery ``include=`` list use,
so the symbols they import are re-exported below.

Where the rest of the pipeline lives: :mod:`context`, :mod:`user_settings`,
:mod:`pipelines`, :mod:`cloud_asr`, :mod:`embeddings`, :mod:`finalize`,
:mod:`downstream`, :mod:`cpu_task`, :mod:`engine_task`.
"""

from __future__ import annotations

import logging
import os
import tempfile
import time
from typing import TYPE_CHECKING
from typing import Any

from app.core import stage_timing
from app.core.celery import celery_app
from app.core.enums import TranscriptionStage
from app.core.queues import GPUPriority
from app.core.task_cancellation import TranscriptionCancelledError
from app.core.task_cancellation import cancellation_scope
from app.core.task_cancellation import stand_down_if_requested
from app.core.task_liveness import run_heartbeat
from app.core.worker_shutdown import TranscriptionAbortedError
from app.db.session_utils import get_refreshed_object
from app.db.session_utils import session_scope
from app.models.media import MediaFile
from app.services.asr.errors import ASRRateLimitedError
from app.utils import benchmark_timing
from app.utils.task_utils import update_task_status

from .cancellation import finish_cancelled
from .cloud_asr import _run_cloud_asr_pipeline
from .context import TranscriptionContext
from .context import _handle_transcription_failure
from .context import _validate_transcription_result
from .context import is_cancelled
from .context import plan_of
from .context import requeue_after_abort
from .context import retry_on_asr_rate_limit
from .cpu_task import transcribe_cpu_task
from .downstream import trigger_automatic_summarization
from .embeddings import _process_speaker_embeddings_native
from .embeddings import _should_use_native_embeddings
from .embeddings import _store_native_centroids_in_v4_staging
from .finalize import _process_and_save_critical
from .notifications import send_progress_notification
from .run_ownership import superseded_or_none as _superseded_or_none
from .user_settings import _get_user_transcription_settings

if TYPE_CHECKING:
    from app.services.asr.base import ASRProvider
    from app.services.pipeline_plan import PipelinePlan

logger = logging.getLogger(__name__)

# Re-exported for callers that predate the split. `dispatch.py`, `postprocess.py` and
# `enrich.py` import these from here, and `core.py` is the module listed in `celery_app`'s
# `include=`, so importing it must still register every transcription task.
__all__ = [
    "TranscriptionContext",
    "_get_user_transcription_settings",
    "_process_speaker_embeddings_native",
    "_should_use_native_embeddings",
    "_store_native_centroids_in_v4_staging",
    "transcribe_cpu_task",
    "transcribe_gpu_task",
    "trigger_automatic_summarization",
]


class CloudASRUnusableError(RuntimeError):
    """The cloud transcription provider a run was planned with cannot be built (#1236).

    ``str()`` is the fixed sentence registered in ``ErrorCategorizationService`` (reason
    ``pipeline_not_runnable``, permanent retry category ``CONFIGURATION_REQUIRED``); the
    underlying exception goes to the ERROR log only.
    """

    def __init__(self) -> None:
        from app.services.error_categorization_service import CLOUD_ASR_UNUSABLE_MESSAGE

        super().__init__(CLOUD_ASR_UNUSABLE_MESSAGE)


def _cloud_asr_provider(user_id: int, plan: PipelinePlan) -> ASRProvider:
    """The cloud ASR provider the plan transcribes with.

    A cloud plan whose provider cannot be built FAILS the run (#1236). It used to fall
    back to local Whisper: ``create_for_user`` degrades a config it cannot load (a key
    that no longer decrypts, a refused endpoint, a removed row) to the env default or to
    local, and this function then returned ``None`` for "local", so the file was
    transcribed on this server against the user's choice, or (lite) failed deep inside the
    engine. Now any construction failure, or a provider other than the one the plan names,
    raises :class:`CloudASRUnusableError`. Errors from ``transcribe()`` itself still
    propagate unchanged. A local plan here is a message queued before the engine became the
    only local route; it fails the same way, and a re-run dispatches it to the engine.

    Raises:
        CloudASRUnusableError: the plan's cloud provider cannot be built, or the plan is local.
    """
    if plan.transcription.engine != "cloud":
        logger.error(
            "A %s plan reached the cloud transcription task; local runs go to the engine",
            plan.transcription.engine,
        )
        raise CloudASRUnusableError()
    from app.services.asr.factory import ASRProviderFactory

    expected = plan.transcription.provider
    try:
        with session_scope() as db:
            provider = ASRProviderFactory.create_for_user(user_id, db)
    except Exception as exc:
        logger.error(
            "Cloud ASR provider %r could not be built for user %d: %s", expected, user_id, exc
        )
        raise CloudASRUnusableError() from exc
    if provider.provider_name != expected:
        logger.error(
            "Cloud ASR provider %r could not be built for user %d (resolved %r instead)",
            expected,
            user_id,
            provider.provider_name,
        )
        raise CloudASRUnusableError()
    return provider


def _finish_failed_or_aborted(
    ctx: TranscriptionContext, task_id: str, file_uuid: str, exc: Exception
) -> dict:
    """Terminal handler for ``transcribe_gpu_task``: distinguish ABORT from FAILURE (#809).

    ABORTED (worker shutting down) and FAILED are genuinely different outcomes and must not
    share a path:

    * An abort is INTERRUPTED work. It must not mark the file errored -- that turns a clean
      restart into a user-visible failure and stops the file being retried -- and it must
      requeue via ``Reject(requeue=True)``. A bare ``raise`` would ACK under
      ``acks_late=True`` and LOSE the transcription.
    * A failure is BROKEN work: mark the file, notify, re-raise unchanged.

    A failure of a run whose cancellation was requested is not a failure (issue #1163): the
    failure policy records it as cancelled, and this RETURNS the cancelled payload instead of
    re-raising, so the message is acked and no ``on_pipeline_error`` runs.

    Returns:
        The cancelled chain payload, only when the run was being cancelled.

    Raises:
        Reject: on abort, to requeue.
        Exception: the original exception, on a real failure.
    """
    if isinstance(exc, TranscriptionAbortedError):
        requeue_after_abort(file_uuid, exc, stage="cloud transcription")
    outcome = _handle_transcription_failure(ctx, task_id, str(exc), "gpu_processing_error")
    if is_cancelled(outcome):
        return outcome
    raise exc


def _validate_and_save_stage_result(
    ctx: TranscriptionContext,
    result: Any,
    preprocess_context: dict,
    diarization_off: bool,
) -> dict:
    """Validate a transcription stage result, save it, and close out the stage's timing.

    Returns the error payload when validation fails, else the chain payload for
    ``finalize_transcription``. Shared by the cloud task and ``engine_save``.
    """
    if isinstance(result, dict):
        result["diarization_disabled"] = diarization_off

    if _validate_transcription_result(result, ctx, ctx.task_id):
        return {
            "status": "error",
            "file_uuid": ctx.file_uuid,
            "file_id": ctx.file_id,
            "task_id": ctx.task_id,
        }

    saved = _process_and_save_critical(ctx, result, preprocess_context)

    # Stage end timestamp for inter-stage gap measurement, plus the ASR provider + model
    # context for the timing table.
    benchmark_timing.mark(ctx.task_id, "gpu_end")
    if isinstance(result, dict):
        benchmark_timing.set_context(
            ctx.task_id,
            {
                "asr_provider": result.get("asr_provider", "local"),
                "asr_model": result.get("asr_model"),
            },
        )
    return saved


def _transcribe_with_cloud_provider(
    ctx: TranscriptionContext, preprocess_context: dict, plan: PipelinePlan
) -> dict:
    """Download the preprocessed audio, run the plan's cloud provider, save the result."""
    from app.services.minio_service import download_temp_audio

    diarization_off = plan.diarization.engine == "off"
    provider = _cloud_asr_provider(ctx.user_id, plan)
    with session_scope() as db:
        media_file = get_refreshed_object(db, MediaFile, ctx.file_id)
        if media_file:
            media_file.diarization_disabled = diarization_off
            db.commit()

    if preprocess_context.get("whisper_model"):
        logger.info(
            "whisper_model override '%s' ignored for cloud ASR provider",
            preprocess_context["whisper_model"],
        )

    with tempfile.TemporaryDirectory() as temp_dir:
        step_start = time.perf_counter()
        local_audio_path = os.path.join(temp_dir, "audio.wav")
        with benchmark_timing.stage(ctx.task_id, "gpu_audio_load"):
            download_temp_audio(ctx.file_uuid, local_audio_path)
        logger.info(
            "TIMING: audio download from temp completed in %.3fs",
            time.perf_counter() - step_start,
        )

        send_progress_notification(
            ctx.user_id,
            ctx.file_id,
            0.25,
            "Starting AI transcription",
            stage=TranscriptionStage.TRANSCRIBE,
        )
        with stage_timing.stage("asr"):
            result = _run_cloud_asr_pipeline(
                ctx,
                local_audio_path,
                preprocess_context.get("min_speakers"),
                preprocess_context.get("max_speakers"),
                preprocess_context.get("num_speakers"),
                provider=provider,
                plan=plan,
                source_language=preprocess_context.get("source_language"),
            )
        return _validate_and_save_stage_result(ctx, result, preprocess_context, diarization_off)


@celery_app.task(
    bind=True,
    name="transcription.gpu_transcribe",
    priority=GPUPriority.USER_IMPORT,
    acks_late=True,
    reject_on_worker_lost=True,
    max_retries=1,
    autoretry_for=(ConnectionError, TimeoutError),
    retry_backoff=True,
    retry_backoff_max=30,
)
def transcribe_gpu_task(self: Any, preprocess_context: dict) -> dict:
    """Cloud transcription (+ the vendor's speakers when planned) and the save to DB.

    Stage 2 of the 3-stage pipeline chain for a cloud ASR plan, on the ``cloud-asr`` queue.
    Receives context from preprocess_for_transcription (CPU), saves segments to DB, returns
    context for finalize_transcription (CPU).
    """
    task_id = preprocess_context["task_id"]
    file_uuid = preprocess_context["file_uuid"]
    # issue #1020: before anything else, including the in_progress write that used to
    # resurrect a run recovery had already failed and replaced.
    superseded = _superseded_or_none(preprocess_context, stage="cloud transcription")
    if superseded is not None:
        return superseded
    file_id = preprocess_context["file_id"]
    user_id = preprocess_context["user_id"]

    # `gpu_received` and `gpu_task_prerun` keep the Redis hash schema the timing tooling reads.
    benchmark_timing.mark(task_id, "gpu_received")
    benchmark_timing.mark(task_id, "gpu_task_prerun")
    benchmark_timing.mark_cold_start(task_id, "gpu")

    ctx = TranscriptionContext(
        task_id=task_id,
        file_id=file_id,
        file_uuid=file_uuid,
        user_id=user_id,
        file_path=preprocess_context["storage_path"],
        file_name=preprocess_context["file_name"],
        content_type=preprocess_context["content_type"],
    )

    # issue #823: bind this run so the cooperative checkpoints know WHICH file they are
    # executing. Everything that can raise TranscriptionCancelledError must sit inside this
    # block -- outside it `stand_down_if_requested` has no run to ask about and silently never
    # fires. The context manager's reset is what stops celery's REUSED pool thread from
    # carrying this run's id into the next task.
    with (
        cancellation_scope(task_id, file_uuid),
        run_heartbeat(task_id),
        stage_timing.bind(task_id, file_id),
    ):
        try:
            # issue #823: catch a cancel that landed while this message sat in the broker
            # queue -- one Redis read, before any download.
            stand_down_if_requested("transcribe_gpu_task.entry")
            with session_scope() as db:
                update_task_status(db, task_id, "in_progress", progress=0.22)
            # What runs is the plan dispatch computed (issue #1225), never a setting re-read.
            return _transcribe_with_cloud_provider(
                ctx, preprocess_context, plan_of(preprocess_context)
            )
        except TranscriptionCancelledError as cancelled:
            # issue #823: MUST sit before `except Exception` below. Returning is what acks the
            # message under acks_late, i.e. what stops the job coming back; the user asked it
            # to stop, unlike #809's shutdown abort which must requeue.
            return finish_cancelled(ctx, task_id, file_uuid, cancelled, stage="cloud transcription")
        except ASRRateLimitedError as exc:
            # Raises celery.exceptions.Retry: a scheduled retry, not a failure, so the file is
            # not marked FAILED here. issue #656 Step 5: MUST sit before `except Exception`
            # below, or `_handle_transcription_failure` would mark the file ERROR and notify on
            # every attempt, including ones that go on to succeed.
            retry_on_asr_rate_limit(self, exc, file_uuid)
        except Exception as e:  # boundary: task body; records the failure, then re-raises
            logger.exception("Cloud transcription failed for file %s", file_uuid)
            return _finish_failed_or_aborted(ctx, task_id, file_uuid, e)
