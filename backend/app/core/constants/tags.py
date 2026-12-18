"""Coded defaults and limits of tags and LLM auto-labels."""

# =============================================================================
# Auto-Label Settings
# =============================================================================

DEFAULT_AUTO_LABEL_CONFIDENCE_THRESHOLD = 0.75
FUZZY_MATCH_THRESHOLD = 0.85

# Origin of a tag or of a file-tag association. A NULL origin (legacy rows) is
# treated as manual wherever origins are ranked. TAG_SOURCE_BULK_GROUP labels
# how a Collection was built and never appears on a tag.
TAG_SOURCE_MANUAL = "manual"
TAG_SOURCE_AUTO_AI = "auto_ai"
TAG_SOURCE_AI_ACCEPTED = "ai_accepted"
TAG_SOURCE_BULK_GROUP = "bulk_group"
