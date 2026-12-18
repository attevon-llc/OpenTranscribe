"""The reads the corpus injector makes about a meeting's file (repository layer, no commits)."""

from __future__ import annotations

from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.models.transcript_segment import TranscriptSegment
from app.services.privacy.purge_file_guard import protected_file_pred


def find_file_by_uuid(db: Session, file_uuid: object) -> MediaFile | None:
    """The file with this uuid, or ``None`` (``uuid`` is unique)."""
    return db.execute(select(MediaFile).where(MediaFile.uuid == file_uuid)).scalar_one_or_none()


def has_segments(db: Session, file_id: int) -> bool:
    """Whether the file has at least one transcript segment."""
    found = db.scalar(
        select(TranscriptSegment.id).where(TranscriptSegment.media_file_id == file_id).limit(1)
    )
    return found is not None


def count_segments(db: Session, file_id: int) -> int:
    """How many transcript segments the file has."""
    return int(
        db.scalar(
            select(func.count(TranscriptSegment.id)).where(
                TranscriptSegment.media_file_id == file_id
            )
        )
        or 0
    )


def is_protected_file(db: Session, file_id: int) -> bool:
    """Whether the file is held or quarantined (``purge_file_guard.protected_file_pred``)."""
    query = select(MediaFile.id).where(MediaFile.id == file_id, protected_file_pred())
    return db.execute(query).first() is not None
