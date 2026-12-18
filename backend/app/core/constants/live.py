"""Coded defaults and limits of live transcription sessions."""

# Live transcription (v0.8.0, issue #69; the v0.8.0 live transcription design notes).
# DB-backed SystemSettings edited in the admin UI with no restart. The engine's infrastructure
# knobs (`max_streams`, `keys_dir`, ...) are in its own TOML, not here.
LIVE_ENABLED_KEY = "live.enabled"
DEFAULT_LIVE_ENABLED = True
LIVE_MAX_SESSIONS_PER_USER_KEY = "live.max_sessions_per_user"
DEFAULT_LIVE_MAX_SESSIONS_PER_USER = 1
#: ``auto`` or one engine of ``models.live_session.ENGINES``; used when a request says ``auto``.
LIVE_DEFAULT_ENGINE_KEY = "live.default_engine"
DEFAULT_LIVE_DEFAULT_ENGINE = "auto"
#: ``follow_batch`` | ``suggestion_only``. Restrict-only: it can only weaken what batch allows.
#: The default is ``suggestion_only`` (H-2 of the live transcription prior-art notes): a name
#: shown on a band nobody has measured on live windows is the failure D17 exists to prevent. An
#: administrator raises it to ``follow_batch`` once HIGH-band precision >= 0.95 is measured (T11).
LIVE_IDENTITY_DISPLAY_KEY = "live.identity_display"
DEFAULT_LIVE_IDENTITY_DISPLAY = "suggestion_only"
# The live match bands are the batch bands (SPEAKER_CONFIDENCE_*) shifted by an offset, in RAW
# cosine, sent to the engine per session (it keeps no threshold of its own). The offsets and the
# matcher parameters are uncalibrated starting values: spike S10 has no result, so they are zero
# and the numbers below are the plan's (hold_ticks) or a conservative guess (the rest) until T11.
LIVE_SPEAKER_BAND_HIGH_OFFSET = 0.0
LIVE_SPEAKER_BAND_MEDIUM_OFFSET = 0.0
#: HIGH needs this much margin over the second best profile.
LIVE_SPEAKER_BAND_MARGIN = 0.05
#: A shown identity is withdrawn only below its band minus this.
LIVE_SPEAKER_BAND_HYSTERESIS = 0.05
#: Consecutive diarization ticks the same top profile must hold before it is shown.
LIVE_SPEAKER_BAND_HOLD_TICKS = 3
#: Clean speech of one speaker needed before a match is considered.
LIVE_SPEAKER_BAND_MIN_EVIDENCE_S = 3.0
#: Seconds without a heartbeat before the sweeper finalises an open session.
LIVE_ABANDON_AFTER_S_KEY = "live.abandon_after_s"
DEFAULT_LIVE_ABANDON_AFTER_S = 120
