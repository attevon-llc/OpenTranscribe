"""``transcription.engine_save``: save an engine result (CPU queue, no GPU slot).

The engine returns the finished transcript: sentences split, duplicates dropped, speakers
assigned, boundaries smoothed and segments merged (``ASSIGNED`` assembly). This task validates
and saves it through ``_validate_and_save_stage_result`` (validation, then
``_process_and_save_critical``), the function the cloud task uses too. Nothing here reads audio.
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
from app.core.task_policy import DurableTask
from app.core.worker_shutdown import TranscriptionAbortedError
from app.engine_client.job import EngineResult
from app.tasks.media.waveform_generation import save_waveform_data

from .cancellation import finish_cancelled
from .context import TranscriptionContext
from .context import _handle_transcription_failure
from .context import is_cancelled
from .context import plan_of
from .context import requeue_after_abort
from .run_ownership import superseded_or_none as _superseded_or_none
from .waveform_peaks import stored_waveform_from_peaks

logger = logging.getLogger(__name__)

#: ``Provenance.asr_provider`` is empty only for a result that did no recognition.
_DEFAULT_PROVIDER = "ot-engine"


@celery_app.task(
    bind=True,
    name="transcription.engine_save",
    base=DurableTask,
    priority=CPUPriority.PIPELINE_CRITICAL,
)
def engine_save(self: Any, engine_payload: dict) -> dict:
    """Save the engine's transcript (stage 3 of the engine chain)."""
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
            return _save_engine_transcript(ctx, engine_payload)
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


def _save_engine_transcript(ctx: TranscriptionContext, engine_payload: dict) -> dict:
    from .core import _validate_and_save_stage_result

    engine_result = EngineResult.deserialize(engine_payload["engine_result"])
    provenance = engine_payload.get("engine_provenance") or {}
    logger.info(
        "TIMING: engine stages for file %s: %s",
        ctx.file_id,
        {k: round(v, 3) for k, v in sorted(engine_result.stage_timings.items())},
    )
    result = engine_result.to_job_result().to_pipeline_dict()
    # The engine already split segments at speaker changes and merged them.
    result["segments_final"] = True
    result["asr_provider"] = provenance.get("asr_provider") or _DEFAULT_PROVIDER
    result["asr_model"] = provenance.get("asr_model")
    result["asr_task"] = provenance.get("asr_task")
    result["asr_routing"] = provenance.get("asr_routing_reason")
    result["word_timing"] = provenance.get("word_timing")
    result["asr_warnings"] = [w for w in provenance.get("asr_warnings", "").split(",") if w]
    result["embed_window_rule"] = provenance.get("embed_window_rule")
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
    save_waveform_data(ctx.file_id, stored)


def _dispatch_waveform_fallback(ctx: TranscriptionContext) -> None:
    from app.tasks.media.waveform_generation import generate_waveform_data_task

    generate_waveform_data_task.delay(file_id=ctx.file_id, task_id=ctx.task_id)
