"""Coded defaults and limits of speakers and speaker profiles."""

# Speaker-profile avatar ceiling. Enforced while the body streams by
# app/middleware/upload_limit.py and again on the parsed file by the endpoint.
MAX_AVATAR_SIZE = 2 * 1024 * 1024  # 2MB

# Speaker analysis pipeline segment duration thresholds
# After merging adjacent segments, only sections above these thresholds are sent to the model.
SPEAKER_SEGMENT_MIN_DURATION = 1.0  # Standard minimum — skip segments shorter than this
SPEAKER_SHORT_SEGMENT_MIN_DURATION = (
    0.5  # Fallback for speakers whose total merged time never reaches 1s
)
