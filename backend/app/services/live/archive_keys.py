"""Where the engine writes a live session's archive (``persist.rs``: ``live/<file uuid>/audio.wav``).

A dependency-free module so the recovery code and the erasure receipt name the same keys.
"""

from __future__ import annotations

ARCHIVE_ROOT = "live"


def archive_prefix(file_uuid: str) -> str:
    """Everything the engine writes for one file (the object and its unfinished uploads)."""
    return f"{ARCHIVE_ROOT}/{file_uuid}/"


def archive_key(file_uuid: str) -> str:
    """The archive object itself."""
    return f"{archive_prefix(file_uuid)}audio.wav"
