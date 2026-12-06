"""Per-job transcription settings shared by the engine job and the CPU task, and the finalize.

``_build_stage_overrides`` / ``_build_engine_config`` freeze an engine job's configuration;
``finalize_raw_inference`` turns the engine's result into the shape the save path reads.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from app.db.session_utils import session_scope
from app.services.privacy.gates import job_privacy_overrides

from .context import TranscriptionContext
from .context import plan_of
from .user_settings import _get_user_language_settings
from .user_settings import _get_user_transcription_settings
from .user_settings import load_vocabulary_terms
from .user_settings import resolve_speaker_range

if TYPE_CHECKING:
    from app.transcription import EngineConfig
    from app.transcription.engine.job import RawInferenceResult

logger = logging.getLogger(__name__)


def _build_engine_config(overrides: dict) -> EngineConfig:
    """Engine config for one job: DB settings > env, with the job's overrides applied.

    The engine job's frozen snapshot (``engine_task._job_inputs``), so it honours the admin
    Engine panel.
    """
    from app.transcription import EngineConfig
    from app.transcription import TranscriptionConfig as _TranscriptionConfig

    config = _TranscriptionConfig.from_environment(**overrides)
    with session_scope() as db:
        engine_config = EngineConfig.from_db_with_env_fallback(db)
    for k, v in overrides.items():
        if hasattr(engine_config, k):
            setattr(engine_config, k, v)
    engine_config._transcription_config = config
    return engine_config


def _resolve_language_settings(
    ctx: TranscriptionContext,
    source_language: str | None,
    translate_to_english: bool | None,
) -> tuple[str, bool]:
    """Resolve language settings from explicit args or user DB settings."""
    if source_language is not None and translate_to_english is not None:
        return source_language, translate_to_english

    with session_scope() as db:
        user_lang_settings = _get_user_language_settings(db, ctx.user_id)
        resolved_lang = source_language or user_lang_settings["source_language"]
        resolved_translate = (
            translate_to_english
            if translate_to_english is not None
            else user_lang_settings["translate_to_english"]
        )

    return resolved_lang, resolved_translate


def _load_file_vocabulary(ctx: TranscriptionContext) -> tuple[str, ...] | None:
    """The custom vocabulary for this file, resolved per task (issue #1117).

    The owner's terms in the file's tenant plus the shared terms visible there (see
    ``load_vocabulary_terms``). It rides on the task's ``TranscriptionConfig`` and reaches
    the decode as faster-whisper ``hotwords``; it is never part of the model cache key.
    """
    with session_scope() as db:
        terms = load_vocabulary_terms(db, ctx.user_id, ctx.file_id)
    cleaned = tuple(t.strip() for t in terms if t and t.strip())
    if cleaned:
        logger.info("Custom vocabulary for file %s: %d terms", ctx.file_id, len(cleaned))
    return cleaned or None


def _build_stage_overrides(ctx: TranscriptionContext, preprocess_context: dict) -> dict:
    """Per-task EngineConfig overrides: language, speaker range, VAD, privacy limits.

    The engine job reads them from its snapshot (``engine_task._job_inputs``).
    """
    min_speakers = preprocess_context.get("min_speakers")
    max_speakers = preprocess_context.get("max_speakers")
    num_speakers = preprocess_context.get("num_speakers")
    source_language = preprocess_context.get("source_language")
    translate_to_english = preprocess_context.get("translate_to_english")
    enable_diarization = plan_of(preprocess_context).diarization.execution == "inline_local"

    source_language, translate_to_english = _resolve_language_settings(
        ctx, source_language, translate_to_english
    )

    with session_scope() as db:
        user_settings = _get_user_transcription_settings(db, ctx.user_id)
    speaker_range = resolve_speaker_range(user_settings, min_speakers, max_speakers, num_speakers)

    return dict(
        source_language=source_language,
        translate_to_english=translate_to_english,
        min_speakers=speaker_range.min_speakers,
        max_speakers=speaker_range.max_speakers,
        num_speakers=speaker_range.num_speakers,
        vad_threshold=user_settings["vad_threshold"],
        vad_min_silence_ms=user_settings["vad_min_silence_ms"],
        vad_min_speech_ms=user_settings["vad_min_speech_ms"],
        vad_speech_pad_ms=user_settings["vad_speech_pad_ms"],
        hallucination_silence_threshold=user_settings["hallucination_silence_threshold"],
        repetition_penalty=user_settings["repetition_penalty"],
        enable_diarization=enable_diarization,
        vocabulary=_load_file_vocabulary(ctx),
        # What the privacy policy forbids for this file's owner and organization (fresh read,
        # restrictions only): no centroids leave the diarizer, no gender is requested.
        **job_privacy_overrides(ctx.file_id),
    )


def finalize_raw_inference(
    raw: RawInferenceResult, file_id: int, *, default_asr_model: str | None
) -> dict:
    """The CPU finalize of an inference result, in the shape ``_process_and_save_critical`` reads.

    ``engine_save`` runs it on the engine's result: ``Engine.run_cpu_finalize`` (dedup, speaker
    assignment), with no audio read from disk.
    """
    from app.transcription import Engine
    from app.transcription.engine.config import EngineConfig

    job_result = Engine(EngineConfig.from_snapshot(raw.config_snapshot)).run_cpu_finalize(raw)

    logger.info(
        "TIMING: engine stages for file %s: %s",
        file_id,
        {k: round(v, 3) for k, v in sorted(job_result.stage_timings.items())},
    )

    raw_dict = job_result.to_pipeline_dict()
    raw_dict.setdefault("asr_provider", "local")
    raw_dict.setdefault("asr_model", default_asr_model)
    return raw_dict
