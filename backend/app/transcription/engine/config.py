"""EngineConfig: the engine job's settings, wrapping TranscriptionConfig."""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field
from typing import TYPE_CHECKING

from app.core.constants import FORCED_ALIGNMENT_LANGUAGES_KEY
from app.core.env import env_bool
from app.core.env import env_raw
from app.core.env import is_truthy
from app.core.scratch_paths import ENGINE_SHARED_VOLUME_DEFAULT
from app.core.scratch_paths import resolve_engine_shared_volume_path

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.transcription.config import TranscriptionConfig


# The single home of the boundary re-check defaults: the dataclass fields below, the admin
# engine-settings endpoint and the boundary resolver all read these.
DEFAULT_BOUNDARY_ACOUSTIC_COSINE_MARGIN = 0.05
DEFAULT_BOUNDARY_ACOUSTIC_MAX_WORD_DUR = 1.0


def parse_alignment_languages(raw: str | None) -> tuple[str, ...]:
    """The stored ``engine.forced_alignment_languages`` as sorted, lower-case, unique codes."""
    return tuple(sorted({p.strip().lower() for p in (raw or "").split(",") if p.strip()}))


@dataclass
class EngineConfig:
    """Combined engine + transcription config.

    Engine-side settings live here; the per-job model and decode settings live on the wrapped
    TranscriptionConfig. ``to_snapshot`` freezes both into the job request
    (``engine_client/request_builder``).
    """

    # Boundary acoustic re-check (issue #193, Phase 3). DB-controlled via
    # engine.boundary_acoustic_* SystemSettings (admin Engine panel) → env → defaults.
    # The engine reassigns short absorbed backchannels by voiceprint; off by default.
    boundary_acoustic_recheck_enabled: bool = False
    boundary_acoustic_cosine_margin: float = DEFAULT_BOUNDARY_ACOUSTIC_COSINE_MARGIN
    boundary_acoustic_max_word_dur: float = DEFAULT_BOUNDARY_ACOUSTIC_MAX_WORD_DUR

    # Languages whose word times the engine re-times by CTC forced alignment (lane RF-AL).
    # DB-controlled via engine.forced_alignment_languages (admin Engine panel); empty = off.
    forced_alignment_languages: tuple[str, ...] = ()

    # Shared-volume handoff path (Opt-3A) — the engine/ namespace of pipeline_scratch
    shared_volume_path: str = ENGINE_SHARED_VOLUME_DEFAULT

    # Internal: wrapped TranscriptionConfig
    _transcription_config: TranscriptionConfig | None = field(default=None, repr=False)

    @classmethod
    def from_db_with_env_fallback(cls, db: Session) -> EngineConfig:
        """Read engine settings from SystemSettings DB, fall back to env vars."""
        from app.services.system_settings_service import get_settings_map

        # Single SELECT for every engine key instead of one round-trip per key.
        vals = get_settings_map(
            db,
            [
                "engine.boundary_acoustic_recheck_enabled",
                "engine.boundary_acoustic_cosine_margin",
                "engine.boundary_acoustic_max_word_dur",
                FORCED_ALIGNMENT_LANGUAGES_KEY,
            ],
        )

        def _bool(key: str, env: str) -> bool:
            v = vals.get(key)
            if v is not None:
                return is_truthy(v)
            return env_bool(env, False)

        def _float(key: str, env: str, default: float) -> float:
            raw = vals.get(key)
            if raw is None:
                raw = env_raw(env)
            if raw is None or raw == "":
                return default
            try:
                return float(raw)
            except (TypeError, ValueError):
                return default

        return cls(
            boundary_acoustic_recheck_enabled=_bool(
                "engine.boundary_acoustic_recheck_enabled",
                "ENGINE_BOUNDARY_ACOUSTIC_RECHECK_ENABLED",
            ),
            boundary_acoustic_cosine_margin=_float(
                "engine.boundary_acoustic_cosine_margin",
                "ENGINE_BOUNDARY_ACOUSTIC_COSINE_MARGIN",
                DEFAULT_BOUNDARY_ACOUSTIC_COSINE_MARGIN,
            ),
            boundary_acoustic_max_word_dur=_float(
                "engine.boundary_acoustic_max_word_dur",
                "ENGINE_BOUNDARY_ACOUSTIC_MAX_WORD_DUR",
                DEFAULT_BOUNDARY_ACOUSTIC_MAX_WORD_DUR,
            ),
            forced_alignment_languages=parse_alignment_languages(
                vals.get(FORCED_ALIGNMENT_LANGUAGES_KEY)
            ),
            shared_volume_path=resolve_engine_shared_volume_path(),
        )

    @property
    def transcription_config(self) -> TranscriptionConfig:
        if self._transcription_config is None:
            from app.transcription.config import TranscriptionConfig

            self._transcription_config = TranscriptionConfig.from_environment()
        return self._transcription_config

    def to_snapshot(self) -> dict:
        """Serialize the job's config for the engine request and the finalize stage."""
        tc = self.transcription_config
        return {
            "boundary_acoustic_recheck_enabled": self.boundary_acoustic_recheck_enabled,
            "boundary_acoustic_cosine_margin": self.boundary_acoustic_cosine_margin,
            "boundary_acoustic_max_word_dur": self.boundary_acoustic_max_word_dur,
            "forced_alignment_languages": list(self.forced_alignment_languages),
            "shared_volume_path": self.shared_volume_path,
            "model_name": tc.model_name,
            "beam_size": tc.beam_size,
            "enable_diarization": tc.enable_diarization,
            "enable_dedup": tc.enable_dedup,
            "enable_native_embeddings": tc.enable_native_embeddings,
            "request_gender": tc.request_gender,
            "enable_overlap_detection": tc.enable_overlap_detection,
            "source_language": tc.source_language,
            "translate_to_english": tc.translate_to_english,
            "min_speakers": tc.min_speakers,
            "max_speakers": tc.max_speakers,
            "num_speakers": tc.num_speakers,
            "overlap_min_duration": tc.overlap_min_duration,
            # Per-file decode settings (issue #1117): without them a job decoded every file
            # with default VAD/accuracy settings and no vocabulary.
            "vad_threshold": tc.vad_threshold,
            "vad_min_silence_ms": tc.vad_min_silence_ms,
            "vad_min_speech_ms": tc.vad_min_speech_ms,
            "vad_speech_pad_ms": tc.vad_speech_pad_ms,
            "hallucination_silence_threshold": tc.hallucination_silence_threshold,
            "repetition_penalty": tc.repetition_penalty,
            "vocabulary": list(tc.vocabulary) if tc.vocabulary else None,
        }
