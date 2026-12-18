"""Coded defaults and limits of the transcription pipeline: user defaults, fairness, VAD."""

# Transcription settings defaults
DEFAULT_GARBAGE_CLEANUP_ENABLED = True
DEFAULT_GARBAGE_CLEANUP_THRESHOLD = 50
# Per-user fairness in the transcription queues (services/transcription_fairness.py).
# A user's runs past this many queued-or-running ones are published one priority step
# lower, so another user's file is not stuck behind a bulk upload. DB-backed
# (SystemSettings key below, read through the settings cache, no restart); 0 disables.
TRANSCRIPTION_FAIR_SHARE_THRESHOLD_KEY = "transcription.fair_share_threshold"
DEFAULT_TRANSCRIPTION_FAIR_SHARE_THRESHOLD = 5

# Hesitation sounds ("um", "uh") in a Parakeet result are dropped by default, the industry
# default (Deepgram `filler_words`, AssemblyAI `disfluencies`); an admin turns verbatim on here.
# SystemSettings `transcription.verbatim_fillers`, read per job, no restart.
VERBATIM_FILLERS_KEY = "transcription.verbatim_fillers"
DEFAULT_VERBATIM_FILLERS = False

# Field groups for the scoped reset (DELETE /user-settings/transcription?group=...).
# The union must equal the fields the PUT handler persists; a unit test enforces it.
TRANSCRIPTION_SETTING_GROUPS: dict[str, tuple[str, ...]] = {
    "language": ("source_language", "translate_to_english", "llm_output_language"),
    "accuracy": (
        "garbage_cleanup_enabled",
        "garbage_cleanup_threshold",
        "vad_threshold",
        "vad_min_silence_ms",
        "vad_min_speech_ms",
        "vad_speech_pad_ms",
        "hallucination_silence_threshold",
        "repetition_penalty",
    ),
    "speakers": (
        "diarization_source",
        "diarization_asr_config_uuid",
    ),
    "engine": ("asr_family",),
}

# Silero VAD defaults — used by faster-whisper BatchedInferencePipeline
DEFAULT_VAD_THRESHOLD = 0.5  # Speech detection sensitivity (0.1-0.95)
DEFAULT_VAD_MIN_SILENCE_MS = 2000  # Min silence to split segments (ms)
DEFAULT_VAD_MIN_SPEECH_MS = 250  # Min speech duration to keep (ms)
DEFAULT_VAD_SPEECH_PAD_MS = 400  # Padding around detected speech (ms)

# Accuracy tuning defaults
DEFAULT_HALLUCINATION_SILENCE_THRESHOLD: float | None = None  # None = disabled
DEFAULT_REPETITION_PENALTY = 1.0  # 1.0 = no penalty
