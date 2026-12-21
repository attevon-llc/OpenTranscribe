"""Transcription configuration: the per-job settings an ``ot-engine`` job is sent with.

``from_environment`` builds the config whose snapshot (``EngineConfig.to_snapshot``) the job
carries: model, language, VAD, accuracy, speaker range and privacy switches.
"""

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from app.core.config import settings
from app.core.env import env_bool
from app.core.env import env_float
from app.core.env import env_int

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

# The per-file "Fast" models. Choosing one runs the file on this server's engine whatever the
# user's transcription provider is (see ``pipeline_plan_inputs.load_plan_inputs``).
LIGHTWEIGHT_MODELS = frozenset({"tiny", "tiny.en", "base", "base.en"})


@dataclass
class TranscriptionConfig:
    """Configuration for one transcription job.

    The engine reads these fields from the job's snapshot (``EngineConfig.to_snapshot``):
    model, language, translate, beam size, VAD, accuracy settings and vocabulary.
    """

    model_name: str = "large-v3-turbo"
    beam_size: int = 5
    source_language: str = "auto"
    translate_to_english: bool = False
    enable_dedup: bool = True
    enable_native_embeddings: bool = True
    #: Ask the engine to classify each speaker's gender from the audio. A per-job value: the
    #: privacy policy (``services/privacy/policy``) turns it off for a file whose owner,
    #: organization or deployment forbids inferring gender, and the engine is then never asked.
    request_gender: bool = True
    enable_diarization: bool = True  # per-run value comes from the PipelinePlan; no env var sets it
    enable_overlap_detection: bool = True
    overlap_min_duration: float = 0.25

    # VAD settings (Silero VAD)
    vad_threshold: float = 0.5
    vad_min_silence_ms: int = 2000
    vad_min_speech_ms: int = 250
    vad_speech_pad_ms: int = 400

    # Accuracy settings
    hallucination_silence_threshold: float | None = None
    repetition_penalty: float = 1.0

    # Custom vocabulary for this file (owner + tenant + instance-wide terms), passed to the
    # decode as ``hotwords``. Resolved per task, never at preload.
    vocabulary: tuple[str, ...] | None = None

    @classmethod
    def from_environment(cls, **overrides: Any) -> "TranscriptionConfig":
        """The deployment's config for an engine job, with task-level overrides applied."""
        config = cls(
            model_name=cls._resolve_model_name(),
            beam_size=env_int("WHISPER_BEAM_SIZE", 5),
            enable_dedup=env_bool("ENABLE_SEGMENT_DEDUP", True),
            enable_native_embeddings=env_bool("USE_NATIVE_SPEAKER_EMBEDDINGS", True),
            enable_overlap_detection=env_bool("ENABLE_OVERLAP_DETECTION", True),
            overlap_min_duration=env_float("OVERLAP_MIN_DURATION", 0.25),
            # Language, VAD and accuracy settings are per job: the task supplies them as
            # overrides (user or deployment settings).
        )
        # All overrides are intentional, including None values like
        # hallucination_silence_threshold=None meaning "disabled".
        for key, value in overrides.items():
            if hasattr(config, key):
                setattr(config, key, value)
        logger.info(
            "TranscriptionConfig: model=%s, beam_size=%d, language=%s, translate=%s",
            config.model_name,
            config.beam_size,
            config.source_language,
            config.translate_to_english,
        )
        return config

    @classmethod
    def _resolve_model_name(cls, db: "Session | None" = None) -> str:
        """Resolve the deployment's Whisper model name: DB -> env -> default.

        ``db`` is read when given (a request's own session, which sees its uncommitted writes), in
        a savepoint so a failed read leaves its transaction usable; otherwise a session of its own
        is opened.

        Resolution order:
        1. SystemSettings DB key ``asr.local_model`` (admin-set)
        2. WHISPER_MODEL environment variable
        3. Hardcoded default ``large-v3-turbo``

        The value is read through ``local_asr_catalog.served_model_id``: an alias becomes its
        catalog id, and a model the engine does not serve (a ``medium`` saved by an older
        release, say) reads as the default model, which is what the engine would run anyway.
        """
        raw = settings.WHISPER_MODEL

        try:
            from app.db.session_utils import session_scope
            from app.services.system.system_setting_queries import find_system_setting

            # On the caller's session the read runs in a savepoint: a failed read rolls back to it,
            # not the caller's transaction, which a later commit (the live token's) still needs.
            if db is not None:
                with db.begin_nested():
                    setting = find_system_setting(db, "asr.local_model")
                    stored = setting.value if setting else None
            else:
                with session_scope() as session:
                    setting = find_system_setting(session, "asr.local_model")
                    stored = setting.value if setting else None
            if stored:
                raw = str(stored)
        except SQLAlchemyError:
            # DB not available (e.g., during testing) — fall back to env
            logger.debug("Could not read asr.local_model from DB, using env var", exc_info=True)

        from app.core.local_asr_catalog import served_model_id

        return served_model_id(raw)
