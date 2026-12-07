"""Transcription configuration: the per-job settings both local routes read.

``from_environment`` builds the frozen snapshot an ``ot-engine`` job is sent with (model,
language, VAD, accuracy, speaker range, privacy switches); ``for_cpu_lightweight`` builds the
config of the CPU Whisper task (faster-whisper int8 on CPU, no speaker detection).
"""

import hashlib
import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from app.core.config import settings
from app.core.env import env_bool
from app.core.env import env_float
from app.core.env import env_int
from app.core.env import env_str

logger = logging.getLogger(__name__)

# Models small enough to run efficiently on CPU (int8).
# These are routed to the CPU worker instead of the engine.
LIGHTWEIGHT_MODELS = frozenset({"tiny", "tiny.en", "base", "base.en"})


@dataclass
class TranscriptionConfig:
    """Configuration for one transcription job.

    Only ``config_hash()``'s fields (model, compute type, device) are load-time for the CPU
    task's cached Whisper model; everything the decode reads (language, translate, beam and
    batch size, VAD, accuracy settings, vocabulary) belongs to the task and is passed per call
    as ``Transcriber.transcribe(audio, options=tc)``. The engine reads the same fields from the
    job's snapshot (``EngineConfig.to_snapshot``).
    """

    model_name: str = "large-v3-turbo"
    compute_type: str = "int8"
    beam_size: int = 5
    batch_size: int = 4
    device: str = "cpu"
    source_language: str = "auto"
    translate_to_english: bool = False
    enable_dedup: bool = True
    min_speakers: int = 1
    max_speakers: int = 20
    num_speakers: int | None = None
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

    def config_hash(self) -> str:
        """Hash of model-loading-relevant config for cache invalidation.

        MD5 is a cache key, never a security control — which is exactly why
        ``usedforsecurity=False`` is required and not merely tidy: without it this call
        RAISES on a host whose OpenSSL enforces FIPS.
        """
        key = f"{self.model_name}:{self.compute_type}:{self.device}"
        return hashlib.md5(key.encode(), usedforsecurity=False).hexdigest()[:12]

    @classmethod
    def from_environment(cls, **overrides: Any) -> "TranscriptionConfig":
        """The deployment's config for an engine job, with task-level overrides applied."""
        config = cls(
            model_name=cls._resolve_model_name(),
            beam_size=env_int("WHISPER_BEAM_SIZE", 5),
            enable_dedup=env_bool("ENABLE_SEGMENT_DEDUP", True),
            min_speakers=settings.MIN_SPEAKERS,
            max_speakers=settings.MAX_SPEAKERS,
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
    def for_cpu_lightweight(cls, **overrides: Any) -> "TranscriptionConfig":
        """Config for CPU-based lightweight transcription (base/tiny models, int8).

        Speaker detection never runs in this stage: a post stage on the engine does it.
        """
        config = cls(
            model_name=env_str("WHISPER_LIGHTWEIGHT_MODEL", "base"),
            enable_diarization=False,
            enable_native_embeddings=False,
            enable_overlap_detection=False,
        )
        for key, value in overrides.items():
            if hasattr(config, key):
                setattr(config, key, value)

        logger.info(
            "TranscriptionConfig (CPU lightweight): model=%s, compute_type=%s, "
            "batch_size=%d, language=%s",
            config.model_name,
            config.compute_type,
            config.batch_size,
            config.source_language,
        )
        return config

    @classmethod
    def _resolve_model_name(cls) -> str:
        """Resolve the deployment's Whisper model name: DB -> env -> default.

        Resolution order:
        1. SystemSettings DB key ``asr.local_model`` (admin-set)
        2. WHISPER_MODEL environment variable
        3. Hardcoded default ``large-v3-turbo``

        The resolved name is passed through ``resolve_loadable_model_name`` so custom
        short names (e.g. ``crisperwhisper``) become the HuggingFace repo id the engine's
        catalog and faster-whisper both know.
        """
        raw = settings.WHISPER_MODEL

        try:
            from app.db.session_utils import session_scope
            from app.models.system_settings import SystemSettings

            with session_scope() as db:
                setting = (
                    db.query(SystemSettings).filter(SystemSettings.key == "asr.local_model").first()
                )
                if setting and setting.value:
                    raw = str(setting.value)
        except SQLAlchemyError:
            # DB not available (e.g., during testing) — fall back to env
            logger.debug("Could not read asr.local_model from DB, using env var", exc_info=True)

        from app.services.asr.model_discovery import resolve_loadable_model_name

        return resolve_loadable_model_name(raw)
