"""Coded defaults and limits of voiceprint upgrade runs."""

# Voiceprint upgrade (v0.8.0 Wave E, the v0.8.0 speaker-embedding cutover design notes).
# DB-backed SystemSettings with these coded defaults; both are RAW cosine, never an OpenSearch
# score. Provisional until L0-G measures them (S4b same-speaker intra_cosine p1; S10's tau at
# FAR 1% for 5 s windows).
VOICEPRINT_UPGRADE_QUALITY_FLOOR_KEY = "voiceprint_upgrade.quality_floor"
VOICEPRINT_UPGRADE_QUALITY_FLOOR = 0.35
VOICEPRINT_UPGRADE_OUTLIER_THRESHOLD_KEY = "voiceprint_upgrade.outlier_threshold"
VOICEPRINT_UPGRADE_OUTLIER_THRESHOLD = 0.45
