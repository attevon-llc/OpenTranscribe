"""Indexes on ``media_file`` that the runner builds concurrently after the upgrade (v480, #69)."""

from __future__ import annotations

from app.db.concurrent_indexes import IndexSpec

#: The live files, for the sweeper's join with their sessions. Partial, so it stays as small as
#: the number of live recordings.
LIVE_FILES = IndexSpec("ix_media_file_live", "media_file", ("id",), where="live")

LIVE_INDEXES = (LIVE_FILES,)
