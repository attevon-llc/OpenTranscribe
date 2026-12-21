"""``transcription.engine_job``: the thin Celery client of the engine (plan section 8).

Celery keeps the job layer (heartbeat, cancel, retry, recovery); the engine does the work. This
task holds a ``JobsService.Submit`` stream open and is I/O bound: it holds no GPU slot, opens no
database session per progress frame and writes nothing to the transcript. It returns the
engine's result in the ``EngineResult`` shape; ``transcription.engine_save`` (CPU queue) saves
it with the function the cloud task uses.

Failure policy (``engine_client.errors.Outcome``, plan section 4.3):

* ``RESOURCE_EXHAUSTED``: ``self.retry(countdown=...)``, never a thread sleep and not counted as a
  stage failure; the countdown is the longer of the engine's ``retry_after`` and an exponential
  backoff on the retry count (``busy_countdown``), plus jitter, capped;
* ``UNAVAILABLE``: an infrastructure requeue, with its own per-file budget;
* ``INVALID_ARGUMENT``: the file fails with the existing user sentence;
* ``INTERNAL``: through the one retry policy (``transcription_retry``);
* ``DEADLINE_EXCEEDED``: one more attempt, then the one retry policy;
* ``FAILED_PRECONDITION`` / a refused secret: an operator alert; the file is not marked and the
  task tries again later;
* ``FAILED_PRECONDITION`` with reason ``EXCEEDS_VRAM_BUDGET`` (a model the engine's GPU can never
  hold): the file fails at once with a fixed sentence, never retried (``EngineCapacityError``).
"""

from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass
from typing import Any

from celery.utils.time import get_exponential_backoff_interval

from app.core import local_asr_catalog
from app.core import stage_timing
from app.core.celery import celery_app
from app.core.constants.engine_roles import ENGINE_BUSY_BACKOFF_BASE_S
from app.core.constants.engine_roles import ENGINE_BUSY_JITTER_S
from app.core.constants.engine_roles import ENGINE_BUSY_MAX_RETRIES
from app.core.constants.engine_roles import ENGINE_BUSY_RETRY_CAP_S
from app.core.constants.engine_roles import ENGINE_STREAM_TIMEOUT_S
from app.core.enums import TranscriptionStage
from app.core.queues import CPUPriority
from app.core.task_cancellation import TranscriptionCancelledError
from app.core.task_cancellation import cancellation_scope
from app.core.task_cancellation import stand_down_if_requested
from app.core.task_liveness import run_heartbeat
from app.core.task_policy import DurableTask
from app.core.worker_shutdown import TranscriptionAbortedError
from app.db.session_utils import session_scope
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.audio_loader import cleanup_shared_volume_wav
from app.engine_client.client import EngineClient
from app.engine_client.client import get_client
from app.engine_client.errors import EngineError
from app.engine_client.errors import Outcome
from app.engine_client.http_auth import engine_secret
from app.engine_client.mapping import job_result_to_engine_result
from app.engine_client.progress import ProgressThrottle
from app.engine_client.request_builder import EngineJobInputs
from app.engine_client.request_builder import build_job_request
from app.engine_client.request_builder import translation_available
from app.engine_client.stream import consume_job
from app.services.diarization.boundary_resolver import BoundarySmoothingConfig
from app.services.jobs.task_status import update_task_status
from app.services.local_models.catalog_profile import HOSTED
from app.services.local_models.catalog_profile import catalog_profile
from app.services.local_models.catalog_profile import require_offered
from app.services.local_models.licence_acceptance import require_accepted
from app.services.notifications.transcription_notifications import send_progress_notification
from app.services.transcription.pipeline_run_queries import require_file
from app.services.transcription.pipeline_run_queries import user_public_uuid
from app.services.transcription.transcription_defaults import get_deployment_verbatim_fillers

from .cancellation import finish_cancelled
from .context import TranscriptionContext
from .context import _handle_transcription_failure
from .context import is_cancelled
from .context import plan_of
from .context import requeue_after_abort
from .engine_routing import EngineRoute
from .pipelines import _build_engine_config
from .pipelines import _build_stage_overrides
from .run_ownership import superseded_or_none as _superseded_or_none

logger = logging.getLogger(__name__)

_JITTER = random.SystemRandom()
#: Seconds before a retry that waits for an operator to fix the deployment.
_PRECONDITION_RETRY_S = 60.0
#: Seconds before the one extra attempt after DEADLINE_EXCEEDED.
_DEADLINE_RETRY_S = 30.0


def engine_model_id(family: str, model_name: str | None) -> str:
    """The engine's model id for a model name: the catalog entry's ``engine_id``.

    Empty means "the family's default": no model named, or a model of another family (a Whisper
    id kept in the plan while the user's family is Parakeet). A name outside the catalog goes
    through unchanged, for the engine to refuse.
    """
    if not model_name:
        return ""
    entry = local_asr_catalog.find(model_name)
    if entry is None:
        return model_name
    return entry.engine_id if entry.family == family else ""


@dataclass(frozen=True)
class AsrModels:
    """What a job asks the engine to run: ``AsrOptions.model``, ``whisper_model`` and the policy."""

    model: str
    whisper_model: str
    allow_reroute: bool


def asr_models(route: EngineRoute, model_name: str | None) -> AsrModels:
    """The models a job names, from its route and the model chosen for it (per file or deployment).

    The Whisper family runs the chosen model by name and never reroutes: an engine that does not
    serve it fails the file instead of running its slot's model. A language-routed family
    (``auto``, ``parakeet``) names the chosen Whisper as ``whisper_model``, the model the engine
    runs for every file it routes to Whisper; Parakeet's language routing is kept. A model named
    for the file is never rerouted (``EngineRoute.explicit_model``).
    """
    model = engine_model_id(route.family, model_name)
    chosen = local_asr_catalog.find(model_name) if model_name else None
    routed_whisper = route.family in ("auto", "parakeet") and not model
    whisper_model = (
        chosen.engine_id if routed_whisper and chosen and chosen.family == "whisper" else ""
    )
    allow_reroute = route.family != "whisper" and not route.explicit_model
    return AsrModels(model=model, whisper_model=whisper_model, allow_reroute=allow_reroute)


def _job_inputs(
    ctx: TranscriptionContext, preprocess_context: dict, route: EngineRoute
) -> EngineJobInputs:
    """Read what the request needs: the file, its owner and the frozen engine configuration."""
    from app.core.config import settings

    overrides = _build_stage_overrides(ctx, preprocess_context)
    snapshot = _build_engine_config(overrides).to_snapshot()
    with session_scope() as db:
        media = require_file(db, ctx.file_id)
        owner_uuid = str(user_public_uuid(db, ctx.user_id))
        verbatim_fillers = get_deployment_verbatim_fillers(db)
        smoothing = BoundarySmoothingConfig.from_db_env(db)
        model_name = preprocess_context.get("whisper_model") or snapshot.get("model_name")
        if model_name:
            # A task queued before the upgrade may name a model the engine does not serve.
            model_name = local_asr_catalog.served_model_id(model_name)
        chosen = local_asr_catalog.find(model_name) if model_name else None
        if chosen is not None:
            require_offered(chosen, db)
            require_accepted(db, chosen)
        models = asr_models(route, model_name)
        return EngineJobInputs(
            job_id=ctx.task_id,
            file_ref=ctx.file_uuid,
            owner_uuid=owner_uuid,
            bucket=settings.MEDIA_BUCKET_NAME,
            key=str(media.storage_path),
            snapshot=snapshot,
            family=route.family,
            model=models.model,
            whisper_model=models.whisper_model,
            allow_reroute=models.allow_reroute,
            deployment_choice=not route.explicit_model,
            audio_stream_index=media.audio_stream_index,
            declared_duration_s=float(media.duration) if media.duration else None,
            # Peaks only when the file has none yet (a reprocess keeps its waveform).
            return_waveform=not media.waveform_data,
            scratch_path=preprocess_context.get("local_wav_path") or "",
            verbatim_fillers=verbatim_fillers,
            smoothing=smoothing,
            hosted_catalog=catalog_profile(db) == HOSTED,
        )


def _stage_timings(result: pb.JobResult) -> dict[str, Any]:
    timings = result.stage_timings
    return {
        "seconds": dict(timings.seconds),
        "transfer": {
            f.name: getattr(timings.transfer, f.name) for f in timings.transfer.DESCRIPTOR.fields
        },
        "decode": {
            f.name: getattr(timings.decode, f.name) for f in timings.decode.DESCRIPTOR.fields
        },
    }


#: ``Provenance.asr_task`` as the value ``media_file.asr_task`` stores (unspecified: nothing ran).
_ASR_TASKS: dict[int, str] = {
    pb.ASR_TASK_TRANSCRIBE: "transcribe",
    pb.ASR_TASK_TRANSLATE: "translate",
}


def _provenance(result: pb.JobResult) -> dict[str, str]:
    p = result.provenance
    facts = {
        "asr_provider": p.asr_provider,
        "asr_model": p.asr_model,
        "asr_routing_reason": p.asr_routing_reason,
        "asr_task": _ASR_TASKS.get(p.asr_task, ""),
        "engine_version": p.engine_version,
        "kernel_tier": p.kernel_tier,
        "segmentation_math": p.segmentation_math,
        "embedding_math": p.embedding_math,
        "embed_window_rule": p.embed_window_rule,
        "word_timing": p.word_timing,
        # Joined here because the facts are one string each; ``engine_save`` splits it again.
        "asr_warnings": ",".join(p.asr_warnings),
    }
    return {k: v for k, v in facts.items() if v}


def _note_translate_fallback(facts: dict[str, str], inputs: EngineJobInputs) -> dict[str, str]:
    """Say in the routing reason that a requested translation ran as a transcription.

    The request builder fell back to ``transcribe`` because the model cannot translate; the
    engine then reports ``user_choice`` or ``auto_speed``, which would hide that the file is not
    in English. A reason that already explains a reroute (language ID, Whisper for translation)
    stays.
    """
    if (
        inputs.snapshot.get("translate_to_english")
        and facts.get("asr_task") == "transcribe"
        and facts.get("asr_routing_reason", "user_choice") in ("user_choice", "auto_speed")
        and not translation_available(inputs)
    ):
        return {**facts, "asr_routing_reason": "translate_unsupported"}
    return facts


def _waveform(result: pb.JobResult) -> dict[str, dict[str, Any]]:
    """The returned peaks, plain data, keyed ``small`` / ``medium`` / ``large``."""
    return {
        name: {
            "data": list(res.data),
            "samples": res.samples,
            "duration": res.duration,
            "sample_rate": res.sample_rate,
        }
        for name, res in result.waveform.items()
    }


def run_engine_job(
    ctx: TranscriptionContext,
    preprocess_context: dict,
    route: EngineRoute,
    client: EngineClient,
) -> dict:
    """Submit the job, follow it, and return the chain payload for ``engine_save``."""

    def notify(progress: float, message: str, stage: TranscriptionStage) -> None:
        send_progress_notification(ctx.user_id, ctx.file_id, progress, message, stage=stage)

    secret = engine_secret() or ""
    inputs = _job_inputs(ctx, preprocess_context, route)
    request = build_job_request(
        inputs,
        secret=secret,
        engine_features=client.capacity(),
    )
    started = time.time()
    result = consume_job(
        client,
        request,
        task_id=ctx.task_id,
        throttle=ProgressThrottle(notify),
        timeout_s=ENGINE_STREAM_TIMEOUT_S,
    )
    # The engine has read the staged WAV; a retry before this point still finds it.
    cleanup_shared_volume_wav(inputs.scratch_path or None)
    provenance = _note_translate_fallback(_provenance(result), inputs)
    from app.services.transcription.pipeline_stage_record_service import record_engine_timings

    record_engine_timings(
        ctx.task_id,
        _stage_timings(result),
        result.audio_duration_s,
        started_at=started,
        engine_version=result.provenance.engine_version or None,
        provenance=provenance,
    )
    return {
        **preprocess_context,
        "engine_result": job_result_to_engine_result(result, task_id=ctx.task_id).serialize(),
        "engine_provenance": provenance,
        # ``None``: the file already has its waveform and none was asked for.
        "engine_waveform": _waveform(result) if inputs.return_waveform else None,
    }


@celery_app.task(
    bind=True,
    name="transcription.engine_job",
    base=DurableTask,
    priority=CPUPriority.PIPELINE_CRITICAL,
    max_retries=ENGINE_BUSY_MAX_RETRIES,
)
def engine_job(self: Any, preprocess_context: dict) -> dict:
    """Run one transcription on the engine (stage 2 of the engine chain)."""
    superseded = _superseded_or_none(preprocess_context, stage="Engine job")
    if superseded is not None:
        return superseded
    task_id = preprocess_context["task_id"]
    file_uuid = preprocess_context["file_uuid"]
    ctx = TranscriptionContext(
        task_id=task_id,
        file_id=preprocess_context["file_id"],
        file_uuid=file_uuid,
        user_id=preprocess_context["user_id"],
        file_path=preprocess_context["storage_path"],
        file_name=preprocess_context["file_name"],
        content_type=preprocess_context["content_type"],
    )
    route = EngineRoute.from_context(preprocess_context.get("engine_route"))
    if route is None:
        raise ValueError("engine_job was published without an engine route")
    plan_of(preprocess_context)  # a malformed context fails here, before the engine is asked
    with (
        cancellation_scope(task_id, file_uuid),
        run_heartbeat(task_id),
        stage_timing.bind(task_id, ctx.file_id),
    ):
        try:
            stand_down_if_requested("engine_job.entry")
            with session_scope() as db:
                update_task_status(db, task_id, "in_progress", progress=0.22)
            return run_engine_job(ctx, preprocess_context, route, get_client())
        except TranscriptionCancelledError as cancelled:
            return finish_cancelled(ctx, task_id, file_uuid, cancelled, stage="engine job")
        except TranscriptionAbortedError as abort:
            requeue_after_abort(file_uuid, abort, stage="engine job")
        except EngineError as exc:
            return _on_engine_error(self, ctx, exc)
        except Exception as exc:  # boundary: the task body records the failure, then re-raises
            logger.exception("Engine job failed for file %s", file_uuid)
            return _record_engine_failure(ctx, exc)


def _record_engine_failure(ctx: TranscriptionContext, exc: Exception) -> dict:
    outcome = _handle_transcription_failure(ctx, ctx.task_id, str(exc), "engine_error")
    if is_cancelled(outcome):
        return outcome
    raise exc


def busy_countdown(retry_after_s: float | None, retries: int) -> float:
    """Seconds before a refused job is submitted again.

    The engine's ``retry_after`` is a hint that can be tens of milliseconds; used alone it made
    every queued file resubmit every few seconds while a model waited for memory. The backoff on
    the retry count is the floor, so the rate falls as the refusal lasts, and the cap bounds it.
    """
    backoff = float(
        get_exponential_backoff_interval(
            factor=ENGINE_BUSY_BACKOFF_BASE_S,
            retries=min(retries, 16),
            maximum=ENGINE_BUSY_RETRY_CAP_S,
        )
    )
    delay = max(retry_after_s or 0.0, backoff) + _JITTER.uniform(0, ENGINE_BUSY_JITTER_S)
    return min(delay, ENGINE_BUSY_RETRY_CAP_S)


def _retry_engine_stage(task: Any, exc: EngineError, countdown: float) -> None:
    """Re-queue this stage after ``countdown`` seconds; the worker thread is not held."""
    raise task.retry(exc=exc, countdown=countdown, max_retries=ENGINE_BUSY_MAX_RETRIES)


def _first_deadline(task_id: str) -> bool:
    """True once per task: the one extra attempt after DEADLINE_EXCEEDED."""
    from app.core.redis import get_redis

    return bool(get_redis().set(f"engine_deadline_retry:{task_id}", 1, nx=True, ex=24 * 3600))


def _on_engine_error(task: Any, ctx: TranscriptionContext, exc: EngineError) -> dict:
    """Apply the plan's table to a typed engine failure."""
    logger.warning("Engine %s (%s) for file %s: %s", exc.status, exc.reason, ctx.file_uuid, exc)
    can_retry = task.request.retries < ENGINE_BUSY_MAX_RETRIES
    if exc.outcome is Outcome.RETRY_LATER and can_retry:
        _retry_engine_stage(task, exc, busy_countdown(exc.retry_after_s, task.request.retries))
    if exc.outcome is Outcome.ALERT_OPERATOR and can_retry:
        logger.error(
            "OPERATOR ALERT: the engine refused file %s (%s). Contract, feature, model "
            "revision or secret mismatch; the file is not marked failed.",
            ctx.file_uuid,
            exc.status,
        )
        _retry_engine_stage(task, exc, _PRECONDITION_RETRY_S)
    if exc.outcome is Outcome.RETRY_ONCE and _first_deadline(ctx.task_id):
        _retry_engine_stage(task, exc, _DEADLINE_RETRY_S)
    if exc.outcome is Outcome.REQUEUE_INFRA:
        from app.services.transcription.transcription_retry import allow_infra_requeue
        from app.services.transcription.transcription_retry import fail_interrupted_run

        allowed, _count = allow_infra_requeue(ctx.file_uuid)
        if allowed:
            requeue_after_abort(ctx.file_uuid, exc, stage="engine job (engine unavailable)")
        fail_interrupted_run(ctx.task_id)
        raise exc
    message = getattr(exc, "user_message", None) or str(exc)
    outcome = _handle_transcription_failure(ctx, ctx.task_id, message, "engine_error")
    if is_cancelled(outcome):
        return outcome
    raise exc
