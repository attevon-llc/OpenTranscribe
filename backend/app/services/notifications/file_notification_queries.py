"""The one read a progress notification makes of its file."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.media import MediaFile


def get_media_file(session: Session, file_id: int) -> MediaFile | None:
    """The file row a notification describes, by primary key; ``None`` when it is gone."""
    return session.scalar(select(MediaFile).where(MediaFile.id == file_id))
