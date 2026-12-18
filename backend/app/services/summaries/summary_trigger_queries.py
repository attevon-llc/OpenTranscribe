"""The one read behind ``POST /files/{file_uuid}/summarize`` that no existing query module holds."""

from sqlalchemy.orm import Session

from app.models.media import MediaFile


def media_file_by_id(db: Session, file_id: int) -> MediaFile | None:
    """The file with this internal id, or ``None``; the caller has already checked access."""
    return db.get(MediaFile, file_id)
