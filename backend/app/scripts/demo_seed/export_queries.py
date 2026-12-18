"""The reads ``export`` makes to turn a processed file back into a bundle transcript."""

from __future__ import annotations

from collections.abc import Collection

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.transcript_segment import TranscriptSegment


def newest_completed_file(db: Session, names: Collection[str]) -> MediaFile | None:
    """The newest completed file whose title or filename is one of ``names``."""
    stmt = (
        select(MediaFile)
        .where(
            MediaFile.status == FileStatus.COMPLETED,
            (MediaFile.title.in_(names)) | (MediaFile.filename.in_(names)),
        )
        .order_by(MediaFile.id.desc())
    )
    return db.scalars(stmt).first()


def speakers_by_id(db: Session, file_id: int) -> dict[int, Speaker]:
    """The file's speakers keyed by id."""
    return {s.id: s for s in db.scalars(select(Speaker).where(Speaker.media_file_id == file_id))}


def ordered_segments(db: Session, file_id: int) -> list[TranscriptSegment]:
    """The file's segments in transcript order."""
    return list(
        db.scalars(
            select(TranscriptSegment)
            .where(TranscriptSegment.media_file_id == file_id)
            .order_by(
                TranscriptSegment.start_time, TranscriptSegment.end_time, TranscriptSegment.id
            )
        )
    )
