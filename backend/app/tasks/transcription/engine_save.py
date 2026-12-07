"""``transcription.engine_save``: finalize and save an engine result (CPU queue, no GPU slot).

The engine returns recognised segments and speaker turns side by side. This task runs the same
two functions the GPU task runs for a local result: ``Engine.run_cpu_finalize`` (through
``pipelines.finalize_raw_inference``) and ``_validate_and_save_stage_result`` (validation, then
``_process_and_save_critical``). The result's ``audio_path`` is empty: nothing here reads audio.
"""

from __future__ import annotations

import logging
from typing import Any

from app.core import stage_timing
from app.core.celery import celery_app
from app.core.queues import CPUPriority
from app.core.task_cancellation import TranscriptionCancelledError
from app.core.task_cancellation import cancellation_scope
from app.core.task_cancellation import stand_down_if_requested
from app.core.task_liveness import run_heartbeat
from app.core.worker_shutdown import TranscriptionAbortedError
from app.tasks.waveform import _save_waveform_data
from app.transcription.engine.job import RawInferenceResult

from .cancellation import finish_cancelled
from .context import TranscriptionContext
from .context import _handle_transcription_failure
from .context import is_cancelled
from .context import plan_of
from .context import requeue_after_abort
from .pipelines import finalize_raw_inference
from .run_ownership import superseded_or_none as _superseded_or_none
from .waveform_peaks import stored_waveform_from_peaks

logger = logging.getLogger(__name__)

#: ``Provenance.asr_provider`` is empty only for a result that did no recognition.
_DEFAULT_PROVIDER = "ot-engine"


@celery_app.task(
    bind=True,
    name="transcription.engine_save",
    priority=CPUPriority.PIPELINE_CRITICAL,
    acks_late=True,
    reject_on_worker_lost=True,
)
def engine_save(self: Any, engine_payload: dict) -> dict:
    """Finalize the engine's result and save the transcript (stage 3 of the engine chain)."""
    superseded = _superseded_or_none(engine_payload, stage="Engine save")
    if superseded is not None:
        return superseded
    task_id = engine_payload["task_id"]
    file_uuid = engine_payload["file_uuid"]
    ctx = TranscriptionContext(
        task_id=task_id,
        file_id=engine_payload["file_id"],
        file_uuid=file_uuid,
        user_id=engine_payload["user_id"],
        file_path=engine_payload["storage_path"],
        file_name=engine_payload["file_name"],
        content_type=engine_payload["content_type"],
    )
    with (
        cancellation_scope(task_id, file_uuid),
        run_heartbeat(task_id),
        stage_timing.bind(task_id, ctx.file_id),
    ):
        try:
            stand_down_if_requested("engine_save.entry")
            return _finalize_and_save(ctx, engine_payload)
        except TranscriptionCancelledError as cancelled:
            return finish_cancelled(ctx, task_id, file_uuid, cancelled, stage="engine save")
        except TranscriptionAbortedError as abort:
            requeue_after_abort(file_uuid, abort, stage="engine save")
        except Exception as exc:  # boundary: records the failure, then re-raises
            logger.exception("Saving the engine result failed for file %s", file_uuid)
            outcome = _handle_transcription_failure(ctx, task_id, str(exc), "engine_save_error")
            if is_cancelled(outcome):
                return outcome
            raise


def _finalize_and_save(ctx: TranscriptionContext, engine_payload: dict) -> dict:
    from .core import _validate_and_save_stage_result

    raw = RawInferenceResult.deserialize(engine_payload["engine_result"])
    provenance = engine_payload.get("engine_provenance") or {}
    result = finalize_raw_inference(raw, ctx.file_id, default_asr_model=None)
    result["asr_provider"] = provenance.get("asr_provider") or _DEFAULT_PROVIDER
    result["asr_model"] = provenance.get("asr_model")
    result["asr_task"] = provenance.get("asr_task")
    result["asr_routing"] = provenance.get("asr_routing_reason")
    diarization_off = plan_of(engine_payload).diarization.engine == "off"
    saved = _validate_and_save_stage_result(ctx, result, engine_payload, diarization_off)
    if saved.get("status") == "success":
        _store_waveform(ctx, engine_payload.get("engine_waveform"))
    return saved


def _store_waveform(ctx: TranscriptionContext, peaks: dict | None) -> None:
    """Write the engine's peaks once, through the one writer the waveform task uses.

    ``peaks`` is ``None`` when the file already had a waveform. When the engine returned peaks
    that cannot be stored, the Python waveform task makes them from the original instead.
    """
    if peaks is None:
        return
    stored = stored_waveform_from_peaks(peaks)
    if stored is None:
        logger.warning(
            "Engine peaks unusable for file %s; falling back to the waveform task", ctx.file_id
        )
        _dispatch_waveform_fallback(ctx)
        return
    _save_waveform_data(ctx.file_id, stored)


def _dispatch_waveform_fallback(ctx: TranscriptionContext) -> None:
    from app.tasks.waveform import generate_waveform_task

    generate_waveform_task.delay(file_id=ctx.file_id, file_uuid=ctx.file_uuid, task_id=ctx.task_id)
