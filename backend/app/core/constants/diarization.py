"""Coded defaults and limits of speaker diarization sources."""

# Diarization source options. What each one resolves to, per transcription engine and
# deployment, is decided in one place: services/pipeline_plan.resolve_pipeline_plan.
# ``asr_config`` = another saved ASR configuration's speaker detection, named by the
# ``transcription_diarization_asr_config_uuid`` user setting.
VALID_DIARIZATION_SOURCES = ("provider", "local", "pyannote", "asr_config", "off")
DEFAULT_DIARIZATION_SOURCE = "provider"

# pyannoteAI's diarization model for its cloud diarization and STT-orchestration APIs.
# precision-2 is deprecated by the vendor on 2026-10-17 (#1153); precision-3 replaces it
# and, like precision-2, supports transcription (community-1 does not).
PYANNOTE_DEFAULT_DIARIZATION_MODEL = "precision-3"
