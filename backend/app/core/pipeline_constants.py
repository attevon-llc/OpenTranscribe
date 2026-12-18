"""Tunables shared by several audio/ASR/task modules, each defined exactly once.

Every constant here used to be an independent per-module copy. Dependency-free on
purpose so the lightest modules can import it.
"""

#: Sample rate (Hz) of the mono audio every decode path hands to the models.
SAMPLE_RATE = 16000

#: Maximum plausible duration of a single word (seconds); longer word timestamps are capped.
MAX_WORD_DURATION = 5.0

#: Cloud ASR word grouping: a silence gap this long (seconds) starts a new segment.
ASR_SEGMENT_MIN_GAP_SECONDS = 0.5

#: Cloud ASR word grouping: a segment reaching this duration (seconds) is force-split.
ASR_SEGMENT_MAX_DURATION_SECONDS = 30.0

#: Files grouped into one Celery batch task by the speaker migration / repair dispatchers.
FILES_PER_BATCH_TASK = 25

#: The fixed user-facing sentence for every issue code. Nothing else (no exception text,
#: no vendor message) is ever put on the wire beside a code.
ISSUE_MESSAGES: dict[str, str] = {
    "pyannote_key_missing": (
        "pyannote.ai speaker detection needs a pyannote.ai API key. Save your key first, "
        "then choose this option."
    ),
    "diarizer_config_missing": (
        "The provider chosen for speaker detection no longer exists or is no longer "
        "shared with you."
    ),
    "diarizer_config_no_speakers": (
        "The provider chosen for speaker detection does not return speakers."
    ),
    "local_asr_unavailable": (
        "This deployment cannot transcribe on this server. Choose a cloud provider."
    ),
    "local_diarization_unavailable": (
        "This deployment has no local speaker detection. Choose pyannote.ai or a provider "
        "that returns speakers."
    ),
    "automatic_needs_speaker_provider": (
        "Your transcription model returns text only and this deployment cannot detect "
        "speakers itself. Choose pyannote.ai or another provider for speaker detection."
    ),
    "asr_no_timing_for_speakers": (
        "Your transcription model returns no timestamps, so speakers cannot be assigned. "
        "Choose a model with word or segment timing, or turn speaker detection off."
    ),
    "automatic_uses_server": (
        "Your transcription model returns text only, so speakers are detected on this server."
    ),
    "segment_timing_only": (
        "Your transcription model returns segment timing only, so a speaker change inside "
        "a segment is not detected."
    ),
    "diarizer_double_billing": (
        "That provider bills a full transcription of every recording and receives the audio, "
        "but only its speakers are used."
    ),
    "diarizer_same_as_transcription": (
        "This is your transcription provider, so its own speaker detection is used and "
        "nothing is billed twice."
    ),
    "source_locked": "Your administrator manages speaker detection for this deployment.",
    "voiceprints_disabled": (
        "Speaker recognition across recordings is turned off for this recording, so no voice "
        "profiles are created or matched. Speakers are still told apart within the recording."
    ),
    "asr_provider_not_allowed": "Your administrator has not enabled this transcription provider.",
    "diarizer_provider_not_allowed": (
        "Your administrator has not enabled this speaker detection provider."
    ),
}
