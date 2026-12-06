"""The playback queries. SQL lives here, in the repository layer, never in a handler or a task."""

from __future__ import annotations

from typing import Any

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.models.media import MediaFile


def store_profile(db: Session, file_id: int, profile: dict[str, Any] | None) -> None:
    """Write (or clear) a file's playback profile, the one writer of the column. Does not commit."""
    db.execute(update(MediaFile).where(MediaFile.id == file_id).values(playback_profile=profile))
