"""The file read behind a transcript document export.

One statement per function, the session first, nothing commits.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.services.files.file_availability import available_pred


def available_media_file(
    db: Session, file_id: int, *, include_quarantined: bool
) -> MediaFile | None:
    """The file row unless it is trashed (or quarantined for a reader without the exemption)."""
    return db.scalars(
        select(MediaFile).where(
            MediaFile.id == file_id, available_pred(include_quarantined=include_quarantined)
        )
    ).first()
