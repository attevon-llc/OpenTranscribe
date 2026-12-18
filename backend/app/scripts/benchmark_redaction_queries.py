"""The reads ``benchmark_redaction --from-db`` makes to pick a representative transcript."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.transcript_segment import TranscriptSegment


def longest_completed_file(db: Session) -> MediaFile | None:
    """The completed file with the longest duration, or ``None``."""
    return (
        db.query(MediaFile)
        .filter(MediaFile.status == FileStatus.COMPLETED, MediaFile.duration.isnot(None))
        .order_by(MediaFile.duration.desc())
        .first()
    )


def ordered_segments(db: Session, file_id: int) -> list[TranscriptSegment]:
    """The file's segments in transcript order."""
    return (
        db.query(TranscriptSegment)
        .filter(TranscriptSegment.media_file_id == file_id)
        .order_by(TranscriptSegment.start_time, TranscriptSegment.end_time, TranscriptSegment.id)
        .all()
    )
