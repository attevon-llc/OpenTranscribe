"""Cloud ASR provider pipeline and cloud diarization merging."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

from app.core.enums import TranscriptionStage
from app.db.session_utils import session_scope
from app.services.file_provenance import inline_speakers_by
from app.services.pipeline_plan import PipelinePlan
from app.utils.task_utils import update_task_status

from .context import TranscriptionContext
from .notifications import send_progress_notification
from .user_settings import _get_user_language_settings
from .user_settings import _get_user_transcription_settings
from .user_settings import load_vocabulary_terms
from .user_settings import resolve_speaker_range

if TYPE_CHECKING:
    from app.services.asr.base import ASRProvider
    from app.services.asr.types import ASRConfig
    from app.services.asr.types import ASRResult
    from app.services.diarization.types import DiarizeResult

logger = logging.getLogger(__name__)

#: Providers translate vendor failures into ``ASRProviderError`` / ``DiarizationProviderFailedError``
#: (both RuntimeErrors); transport and bad-payload failures arrive as OSError / ValueError.
_PROVIDER_ERRORS = (RuntimeError, OSError, ValueError)


def _convert_asr_result_to_segments(result: ASRResult, media_file_id: int) -> list[dict]:
    """
    Convert an ASRResult from a cloud provider to the segment dict format used by storage.

    Args:
        result: ASRResult instance from a cloud ASR provider
        media_file_id: ID of the media file (unused here, kept for signature clarity)

    Returns:
        List of segment dicts matching the format expected by save_transcript_segments
        and process_segments_with_speakers.

    Notes:
        - Handles ``segment.words`` being None or an empty list (returns ``words: []``).
        - Handles ``segment.speaker`` being None (non-diarized providers).
        - Handles ``segment.confidence`` being None (mapped to None in output dict,
          which ``save_transcript_segments`` accepts via ``.get("confidence")``).
        - Each word dict uses the key ``"score"`` (not ``"confidence"``) to match
          the WhisperX output convention expected by ``process_segments_with_speakers``.
        - An empty ``result.segments`` list produces an empty return value, which is
          then caught by ``_validate_transcription_result`` in the calling pipeline.
    """
    segments = []
    for seg in result.segments:
        words = []
        for w in seg.words or []:
            words.append(
                {
                    "word": w.word,
                    "start": w.start,
                    "end": w.end,
                    "score": w.confidence if w.confidence is not None else 1.0,
                }
            )
        segments.append(
            {
                "start": seg.start,
                "end": seg.end,
                "text": seg.text,
                "speaker": seg.speaker,  # already SPEAKER_XX format or None
                "confidence": seg.confidence,  # may be None — safe for .get("confidence")
                "words": words,
            }
        )
    return segments


def _run_parallel_cloud_asr_and_diarization(
    ctx: TranscriptionContext,
    audio_file_path: str,
    asr_config: ASRConfig,
    asr_provider: ASRProvider,
    progress_callback: Callable[[float, str], None] | None,
    plan: PipelinePlan,
    min_speakers: int = 1,
    max_speakers: int = 20,
    num_speakers: int | None = None,
) -> tuple[ASRResult, DiarizeResult | None]:
    """Run cloud ASR and the plan's cloud speaker detector in parallel.

    Both are I/O-bound HTTP calls, so ThreadPoolExecutor is the right pattern
    (consistent with migration_pipeline.py, speaker_attribute_task.py, llm_service.py).

    Returns:
        ``(asr_result, diarize_result)``. ``diarize_result`` is ``None`` when the detector
        failed (non-fatal) or returned no turns; the caller merges the turns with
        ``assign_speakers``, the one merge (plan C7, #1226).
    """
    from concurrent.futures import ThreadPoolExecutor

    from app.services.diarization.factory import DiarizationProviderFactory
    from app.services.diarization.types import DiarizeConfig

    # Built BEFORE either leg starts, in a read-only session closed before any HTTP. A
    # pyannote.ai plan with no usable key raises DiarizationNotConfiguredError here
    # (issue #1204), so the file fails visibly without the user being billed for a cloud
    # ASR run.
    with session_scope() as db:
        diarize_provider = DiarizationProviderFactory.create_for_engine(
            plan.diarization.engine,
            ctx.user_id,
            db,
            config_uuid=plan.diarization.config_uuid,
        )

    diarize_config = DiarizeConfig(
        min_speakers=min_speakers,
        max_speakers=max_speakers,
        num_speakers=num_speakers,
    )

    logger.info(
        "Starting parallel cloud ASR (%s) + diarization (%s) for file %d",
        asr_provider.provider_name,
        diarize_provider.provider_name,
        ctx.file_id,
    )

    asr_result: ASRResult | None = None
    diarize_result: DiarizeResult | None = None
    asr_error: Exception | None = None
    diarize_error: Exception | None = None

    def run_asr() -> ASRResult:
        return asr_provider.transcribe(audio_file_path, asr_config, progress_callback)

    def run_diarize() -> DiarizeResult:
        return diarize_provider.diarize(audio_file_path, diarize_config)

    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="cloud-parallel") as pool:
        asr_future = pool.submit(run_asr)
        diarize_future = pool.submit(run_diarize)
    # Leaving the pool context waited for both legs; each outcome is collected below.

    # Collect results
    try:
        asr_result = asr_future.result()
    except _PROVIDER_ERRORS as e:
        asr_error = e
        logger.error("Parallel cloud ASR failed", exc_info=True)

    try:
        diarize_result = diarize_future.result()
    except _PROVIDER_ERRORS as e:
        diarize_error = e
        logger.error("Parallel cloud diarization failed", exc_info=True)

    # ASR failure is fatal — can't proceed without transcript
    if asr_error:
        # Re-raise a classified error (e.g. ASRRateLimitedError) UNCHANGED, not wrapped in a
        # plain RuntimeError — wrapping would lose the type transcribe_gpu_task's except
        # ASRRateLimitedError clause matches on, silently turning off the retry for every job
        # that goes through this parallel ASR+diarization path (``parallel_cloud``).
        from app.services.asr.errors import ASRProviderError

        if isinstance(asr_error, ASRProviderError):
            raise asr_error
        raise RuntimeError(f"Cloud ASR transcription failed: {asr_error}") from asr_error

    if asr_result is None:
        raise RuntimeError("Cloud ASR transcription returned no result")

    # Diarization failure is non-fatal — return ASR result without speakers
    if diarize_error or diarize_result is None:
        logger.warning("Cloud diarization failed, proceeding without speakers: %s", diarize_error)
        return asr_result, None
    if not diarize_result.segments:
        logger.warning("Cloud diarization returned no speaker turns; proceeding without speakers")
        return asr_result, None

    logger.info(
        "Parallel cloud pipeline complete: ASR=%s, diarization=%s, file=%d",
        asr_provider.provider_name,
        diarize_provider.provider_name,
        ctx.file_id,
    )
    return asr_result, diarize_result


def _merge_turns(
    raw_segments: list[dict], diarize_result: DiarizeResult, plan: PipelinePlan
) -> None:
    """Assign the detector's speaker turns to the converted segments, in place.

    One merge for every engine (``assign_speakers``), at the plan's merge granularity
    (plan C7): ``word`` per timed word; anything else at segment level, where each segment
    takes the speaker who overlaps it most. Never the segment midpoint: a short turn on the
    midpoint would win a 30-second segment, and a midpoint in a pause between two turns
    would leave it with no speaker (#1236).
    """
    from app.transcription.speaker_assigner import assign_speakers
    from app.transcription.speaker_assigner import diarize_segments_to_frame

    assign_speakers(
        diarize_segments_to_frame(diarize_result.segments),
        {"segments": raw_segments},
        granularity="word" if plan.diarization.merge == "word" else "segment",
    )


def _run_cloud_asr_pipeline(
    ctx: TranscriptionContext,
    audio_file_path: str,
    min_speakers: int | None,
    max_speakers: int | None,
    num_speakers: int | None,
    provider: ASRProvider | None = None,
    *,
    plan: PipelinePlan,
    source_language: str | None = None,
) -> dict:
    """
    Run the cloud ASR transcription pipeline for a non-local provider.

    Args:
        ctx: Transcription context
        audio_file_path: Path to the prepared audio file
        min_speakers: Optional minimum speakers hint
        max_speakers: Optional maximum speakers hint
        num_speakers: Optional fixed speaker count
        provider: Already-instantiated ASR provider (avoids a redundant DB lookup).
            If None, a new provider is created from DB config (fallback path).
        plan: The run's pipeline plan. ``inline_asr`` asks the vendor for speakers,
            ``parallel_cloud`` runs the plan's cloud detector beside it; anything else
            (off, or a post stage that detects speakers after this) asks for text only.
        source_language: Language forced for this run; ``None`` = the user's saved setting.

    Returns:
        Result dict with 'segments' and 'language' keys matching the WhisperX format
    """
    from app.services.asr.factory import ASRProviderFactory
    from app.services.asr.types import ASRConfig

    with session_scope() as db:
        # Re-use the already-created provider if supplied; otherwise create a fresh one.
        # This prevents a redundant DB round-trip when called from _process_file_in_temp_dir.
        if provider is None:
            provider = ASRProviderFactory.create_for_user(ctx.user_id, db)
        user_lang_settings = _get_user_language_settings(db, ctx.user_id)

        vocab_terms = load_vocabulary_terms(db, ctx.user_id, ctx.file_id)

    logger.info(
        f"Running cloud ASR pipeline with provider '{provider.provider_name}' "
        f"for file {ctx.file_id}"
        + (f" ({len(vocab_terms)} vocabulary terms)" if vocab_terms else "")
    )

    send_progress_notification(
        ctx.user_id,
        ctx.file_id,
        0.4,
        "Running cloud ASR transcription",
        stage=TranscriptionStage.TRANSCRIBE,
    )

    # Only request diarization when the provider actually supports it; passing
    # enable_diarization=True to a provider that doesn't support it (e.g. OpenAI
    # whisper-1) wastes the parameter and can confuse the response parser.
    # Guard translation: only enable if provider supports it
    translate_requested = user_lang_settings["translate_to_english"]
    translate_enabled = translate_requested and provider.supports_translation()
    if translate_requested and not provider.supports_translation():
        logger.warning(
            "Provider %s does not support translation — proceeding without translation",
            provider.provider_name,
        )

    # Read user's speaker settings from DB (task param > user DB > env var)
    with session_scope() as db:
        user_settings = _get_user_transcription_settings(db, ctx.user_id)
    speaker_range = resolve_speaker_range(user_settings, min_speakers, max_speakers, num_speakers)

    config = ASRConfig(
        # A language forced for this run beats the user's saved one (issue #1263).
        language=source_language or user_lang_settings["source_language"],
        min_speakers=speaker_range.min_speakers,
        max_speakers=speaker_range.max_speakers,
        num_speakers=speaker_range.num_speakers,
        enable_diarization=(
            plan.diarization.execution == "inline_asr" and provider.supports_diarization()
        ),
        translate_to_english=translate_enabled,
        vocabulary=vocab_terms if vocab_terms else None,
    )

    # Providers report (progress, message) only; every frame from them is transcription.
    def cloud_progress_callback(progress: float, message: str) -> None:
        with session_scope() as db:
            update_task_status(db, ctx.task_id, "in_progress", progress=progress)
        send_progress_notification(
            ctx.user_id, ctx.file_id, progress, message, stage=TranscriptionStage.TRANSCRIBE
        )

    with session_scope() as db:
        update_task_status(db, ctx.task_id, "in_progress", progress=0.4)

    # Parallel cloud execution: ASR + a cloud speaker detector simultaneously
    diarize_result = None
    if plan.diarization.execution == "parallel_cloud":
        asr_result, diarize_result = _run_parallel_cloud_asr_and_diarization(
            ctx,
            audio_file_path,
            config,
            provider,
            cloud_progress_callback,
            plan,
            min_speakers=speaker_range.min_speakers,
            max_speakers=speaker_range.max_speakers,
            num_speakers=speaker_range.num_speakers,
        )
    else:
        asr_result = provider.transcribe(audio_file_path, config, cloud_progress_callback)

    # Convert ASRResult to the dict format the rest of the pipeline expects
    raw_segments = _convert_asr_result_to_segments(asr_result, ctx.file_id)
    if diarize_result is not None:
        _merge_turns(raw_segments, diarize_result, plan)

    seg_speakers: set[str] = {s["speaker"] for s in raw_segments if s.get("speaker")}
    logger.info(
        "Cloud ASR pipeline: %d raw segments, %d speakers (%s), speakers by %s for file %d",
        len(raw_segments),
        len(seg_speakers),
        sorted(seg_speakers) if seg_speakers else "none",
        plan.diarization.execution,
        ctx.file_id,
    )

    # The engine that ACTUALLY served diarization, read off the DiarizeResult itself, so this
    # reports what really ran rather than what was configured. None in the two cases where
    # nothing diarized separately: the `else` branch above (ASR only) and the non-fatal
    # diarization failure (or an empty result).
    #
    # ⚠️ Do NOT substitute a default here or downstream. These were dropped on the floor until
    # issue #28, and `finalize.py` covered for it with a hardcoded
    # "pyannote/speaker-diarization-community-1" — correct only by luck, because the local
    # provider happens to serve those weights. Any other diarization provider on this path was
    # recorded under PyAnnote's name, while `diarization_provider` went to NULL beside it.
    diar_meta = (
        {
            "diarization_provider": diarize_result.provider_name,
            "diarization_model": diarize_result.model_name,
        }
        if diarize_result is not None
        else {}
    )
    # A vendor that returned its own speakers (inline_asr) is the detector: record its id.
    inline = inline_speakers_by(asr_result, config.enable_diarization)

    return {
        "segments": raw_segments,
        "language": asr_result.language,
        "asr_provider": asr_result.provider_name,
        "asr_model": asr_result.model_name,
        # What the provider was asked: translation is dropped above when it cannot translate.
        "asr_task": "translate" if config.translate_to_english else "transcribe",
        "diarization_provider": diar_meta.get("diarization_provider") or inline.get("provider"),
        "diarization_model": diar_meta.get("diarization_model") or inline.get("model"),
    }
