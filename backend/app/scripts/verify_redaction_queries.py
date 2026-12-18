"""The reads ``verify_redaction`` makes on its own synthetic file."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.models.transcript_segment import TranscriptSegment
from app.models.user import User


def first_user(db: Session) -> User | None:
    """Any account, to own the synthetic file (``None`` on an empty database)."""
    return db.query(User).first()


def ordered_segments(db: Session, file_id: int) -> list[TranscriptSegment]:
    """The file's segments in transcript order."""
    return (
        db.query(TranscriptSegment)
        .filter(TranscriptSegment.media_file_id == file_id)
        .order_by(TranscriptSegment.start_time, TranscriptSegment.end_time, TranscriptSegment.id)
        .all()
    )


def find_media_file(db: Session, file_id: int) -> MediaFile | None:
    """The file with this id, or ``None``."""
    return db.query(MediaFile).filter(MediaFile.id == file_id).first()
