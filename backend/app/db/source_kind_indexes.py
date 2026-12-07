"""Index on ``media_file.source_kind`` that the runner builds concurrently after the upgrade (v494)."""

from __future__ import annotations

from app.db.concurrent_indexes import IndexSpec

#: "My imported transcripts" (`WHERE user_id = :u AND source_kind = 'import'`). Partial: nearly
#: every file is an upload (``source_kind IS NULL``) and needs no entry.
USER_SOURCE_KIND = IndexSpec(
    "ix_media_file_user_source_kind",
    "media_file",
    ("user_id", "source_kind"),
    where="source_kind IS NOT NULL",
)

SOURCE_KIND_INDEXES = (USER_SOURCE_KIND,)
