"""The one read the content audit makes of its own: a file by uuid, for an event named by uuid."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.media import MediaFile


def file_by_uuid(db: Session, file_uuid: str) -> MediaFile | None:
    """The file with this uuid (any tenant: the audit records what happened, wherever), or ``None``."""
    return db.scalars(select(MediaFile).where(MediaFile.uuid == file_uuid)).first()
