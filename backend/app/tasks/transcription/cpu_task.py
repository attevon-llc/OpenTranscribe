"""Stage 2 alternative: lightweight Whisper transcription on CPU (full image only).

Transcription only. Speaker detection for a CPU-transcribed file runs AFTER this stage, as
the post stage the pipeline plan names (``post_stage_local`` on this server's engine, or
``post_stage_cloud`` on pyannote.ai), dispatched by ``postprocess.finalize_transcription``.
"""

import logging
import os
import tempfile
from typing import Any

from app.core import stage_timing
from app.core.celery import celery_app
from app.core.config import settings
from app.core.enums import TranscriptionStage
from app.core.task_cancellation import TranscriptionCancelledError
from app.core.task_cancellation import cancellation_scope
from app.core.task_cancellation import stand_down_if_requested
from app.core.task_liveness import run_heartbeat
from app.core.worker_shutdown import TranscriptionAbortedError
from app.db.session_utils import get_refreshed_object
from app.db.session_utils import session_scope
from app.models.media import MediaFile
from app.transcription.config import LIGHTWEIGHT_MODELS
from app.utils import benchmark_timing
from app.utils.task_utils import update_task_status

from .cancellation import finish_cancelled
from .context import TranscriptionContext
from .context import _handle_transcription_failure
from .context import _validate_transcription_result
from .context import is_cancelled
from .context import plan_of
from .context import requeue_after_abort
from .finalize import _process_and_save_critical
from .notifications import send_progress_notification
from .pipelines import _load_file_vocabulary
from .pipelines import _resolve_language_settings
from .run_ownership import superseded_or_none
from .user_settings import _get_user_transcription_settings

logger = logging.getLogger(__name__)


def _run_cpu_transcription(
    ctx: TranscriptionContext,
    audio_file_path: str,
    source_language: str | None = None,
    translate_to_english: bool | None = None,
    whisper_model: str | None = None,
    diarization_off: bool = True,
) -> dict:
    """Run lightweight Whisper transcription on CPU (no speaker detection in this stage)."""
    from app.transcription import Engine
    from app.transcription import EngineConfig
    from app.transcription import JobSpec
    from app.transcription import TranscriptionConfig

    source_language, translate_to_english = _resolve_language_settings(
        ctx, source_language, translate_to_english
    )

    # Get user's transcription tuning settings
    with session_scope() as db:
        user_settings = _get_user_transcription_settings(db, ctx.user_id)

    overrides = dict(
        source_language=source_language,
        translate_to_english=translate_to_english,
        vad_threshold=user_settings["vad_threshold"],
        vad_min_silence_ms=user_settings["vad_min_silence_ms"],
        vad_min_speech_ms=user_settings["vad_min_speech_ms"],
        vad_speech_pad_ms=user_settings["vad_speech_pad_ms"],
        hallucination_silence_threshold=user_settings["hallucination_silence_threshold"],
        repetition_penalty=user_settings["repetition_penalty"],
        vocabulary=_load_file_vocabulary(ctx),
    )

    if whisper_model and whisper_model in LIGHTWEIGHT_MODELS:
        overrides["model_name"] = whisper_model

    config = TranscriptionConfig.for_cpu_lightweight(**overrides)

    with session_scope() as db:
        update_task_status(db, ctx.task_id, "in_progress", progress=0.4)

    send_progress_notification(
        ctx.user_id,
        ctx.file_id,
        0.4,
        "Running fast CPU transcription",
        stage=TranscriptionStage.TRANSCRIBE,
    )

    def progress_callback(
        progress: float,
        message: str,
        stage: TranscriptionStage = TranscriptionStage.TRANSCRIBE,
    ) -> None:
        with session_scope() as db:
            update_task_status(db, ctx.task_id, "in_progress", progress=progress)
        send_progress_notification(ctx.user_id, ctx.file_id, progress, message, stage=stage)

    engine_config = EngineConfig()
    engine_config._transcription_config = config
    job = JobSpec(audio_path=audio_file_path, task_id=ctx.task_id)
    raw_result = (
        Engine(engine_config).process(job, progress_callback=progress_callback).to_pipeline_dict()
    )

    if isinstance(raw_result, dict):
        raw_result.setdefault("asr_provider", "local")
        raw_result.setdefault("asr_model", config.model_name)
        raw_result["diarization_disabled"] = diarization_off

    return raw_result


def _refuse_on_lite() -> None:
    """Lite ships no faster-whisper (#1228, plan A7).

    Dispatch never routes a lite run here; a message that still arrives (queued before an
    upgrade, or published by hand) fails with the plan's fixed sentence and a permanent
    configuration category, before any audio is fetched, instead of a
    ``ModuleNotFoundError`` from inside the transcriber.

    Raises:
        PipelinePlanRefusedError: on a lite deployment.
    """
    if str(settings.DEPLOYMENT_MODE).strip().lower() == "lite":
        from app.core.exceptions import PipelinePlanRefusedError
        from app.services.pipeline_plan import ISSUE_MESSAGES

        code = "local_asr_unavailable"
        raise PipelinePlanRefusedError(code, ISSUE_MESSAGES[code])


@celery_app.task(
    bind=True,
    name="transcription.cpu_transcribe",
    acks_late=True,
    reject_on_worker_lost=True,
    max_retries=1,
    autoretry_for=(ConnectionError, TimeoutError),
    retry_backoff=True,
    retry_backoff_max=30,
)
def transcribe_cpu_task(self: Any, preprocess_context: dict) -> dict:
    """CPU-only: Lightweight Whisper transcription (base/tiny models).

    Stage 2 alternative for the 3-stage pipeline chain. Runs on the CPU worker
    instead of GPU, using a small Whisper model with int8 quantization. Speakers are
    detected afterwards by the post stage the plan names, unless the plan says off.
    """
    task_id = preprocess_context["task_id"]
    file_uuid = preprocess_context["file_uuid"]
    # issue #1020: a run recovery already replaced must not resurrect its Task row.
    superseded = superseded_or_none(preprocess_context, stage="CPU transcription")
    if superseded is not None:
        return superseded
    file_id = preprocess_context["file_id"]
    user_id = preprocess_context["user_id"]

    benchmark_timing.mark(task_id, "gpu_received")  # re-use key for CPU fast path
    benchmark_timing.mark(task_id, "gpu_task_prerun")
    benchmark_timing.mark_cold_start(task_id, "cpu_transcribe")

    ctx = TranscriptionContext(
        task_id=task_id,
        file_id=file_id,
        file_uuid=file_uuid,
        user_id=user_id,
        file_path=preprocess_context["storage_path"],
        file_name=preprocess_context["file_name"],
        content_type=preprocess_context["content_type"],
    )

    # issue #823: bind this run so the cooperative checkpoints inside the engine know WHICH
    # file they are executing. Everything that can raise TranscriptionCancelledError must sit
    # inside this block -- outside it `stand_down_if_requested` has no run to ask about and
    # silently never fires. The context manager's reset is what stops celery's REUSED pool
    # thread from carrying this run's id into the next task.
    with (
        cancellation_scope(task_id, file_uuid),
        run_heartbeat(task_id),
        stage_timing.bind(task_id, file_id),
    ):
        try:
            # issue #823: the cheapest place to catch a cancel that landed while this
            # message sat in the broker queue -- one Redis read, before any download,
            # model warm-up or GPU allocation. The engine's own entry checkpoints cover
            # the stage bodies; this covers everything the task does before reaching one.
            stand_down_if_requested("transcribe_cpu_task.entry")
            _refuse_on_lite()

            from app.services.minio_service import download_temp_audio

            with session_scope() as db:
                update_task_status(db, task_id, "in_progress", progress=0.22)

            with tempfile.TemporaryDirectory() as temp_dir:
                # Download preprocessed audio from MinIO temp
                local_audio_path = os.path.join(temp_dir, "audio.wav")
                with benchmark_timing.stage(task_id, "gpu_audio_load"):
                    download_temp_audio(file_uuid, local_audio_path)

                send_progress_notification(
                    user_id,
                    file_id,
                    0.25,
                    "Starting fast CPU transcription",
                    stage=TranscriptionStage.TRANSCRIBE,
                )

                diarization_off = plan_of(preprocess_context).diarization.engine == "off"
                with session_scope() as db:
                    media_file = get_refreshed_object(db, MediaFile, file_id)
                    if media_file:
                        media_file.diarization_disabled = diarization_off
                        db.commit()

                whisper_model = preprocess_context.get("whisper_model")

                result = _run_cpu_transcription(
                    ctx,
                    local_audio_path,
                    source_language=preprocess_context.get("source_language"),
                    translate_to_english=preprocess_context.get("translate_to_english"),
                    whisper_model=whisper_model,
                    diarization_off=diarization_off,
                )

                # Validate result
                validation_error = _validate_transcription_result(result, ctx, task_id)
                if validation_error:
                    return {
                        "status": "error",
                        "file_uuid": file_uuid,
                        "file_id": file_id,
                        "task_id": task_id,
                    }

                # Process speakers, save to DB (same as GPU path)
                cpu_result = _process_and_save_critical(ctx, result, preprocess_context)
                benchmark_timing.mark(task_id, "gpu_end")
                return cpu_result

        except (ConnectionError, TimeoutError):
            # Let autoretry_for handle these silently ON A RETRYABLE ATTEMPT — running
            # the failure side effects here (ERROR status, user notification,
            # quota-release) would fire BEFORE Celery's retry wrapper ever sees the
            # exception, producing a false failure notification for a transient blip
            # the task is about to retry. But once retries are exhausted this IS the
            # final failure — Celery will not attempt again — so it must still be
            # reported like any other terminal error.
            if self.request.retries < self.max_retries:
                raise
            logger.error(f"CPU transcription failed for file {file_uuid} after all retries")
            _handle_transcription_failure(
                ctx, task_id, "Connection or timeout error", "cpu_processing_error"
            )
            raise
        except TranscriptionCancelledError as cancelled:
            # issue #823: MUST sit before `except Exception` below, for the same reason the
            # abort branch does — routed through the generic handler a user's own cancel would
            # be reported back to them as a failed transcription. It must NOT go through
            # `requeue_after_abort` either: requeueing would hand the cancelled job to the next
            # worker and the file would go back to processing seconds after the UI said it had
            # stopped.
            #
            # On this leg the only checkpoint that can fire once transcription is under way is
            # `transcriber.transcribe`'s segment loop, so cancel latency here is one decode
            # batch plus the poll interval.
            return finish_cancelled(ctx, task_id, file_uuid, cancelled, stage="CPU transcription")
        except TranscriptionAbortedError as abort:
            # issue #809: MUST sit before `except Exception` below. An abort is INTERRUPTED work,
            # not broken work — routed through the generic handler it would mark the file ERROR,
            # notify the user, and then `raise`, which under `acks_late=True` ACKS the message and
            # LOSES the transcription. `requeue_after_abort` rejects with requeue=True so the broker
            # redelivers it to the next worker instead.
            #
            # No WAV cleanup to skip here: this task's audio lives in a
            # `tempfile.TemporaryDirectory()` whose context manager has already unlinked it by the
            # time this handler runs, and the redelivered attempt re-downloads from MinIO.
            requeue_after_abort(file_uuid, abort, stage="CPU transcription")
        except Exception as e:
            logger.error(f"CPU transcription failed for file {file_uuid}: {e}")
            outcome = _handle_transcription_failure(ctx, task_id, str(e), "cpu_processing_error")
            if is_cancelled(outcome):
                return outcome  # issue #1163: cancelled mid-stage -- ack, do not fail
            raise
