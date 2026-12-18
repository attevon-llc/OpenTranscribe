"""Transcript reads the tasks share: the repository layer. Nothing here commits."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.transcript_segment import TranscriptSegment


def file_segments_in_order(db: Session, file_id: int) -> list[TranscriptSegment]:
    """Every transcript segment of the file in time order (one file's segments are bounded)."""
    return list(
        db.execute(
            select(TranscriptSegment)
            .where(TranscriptSegment.media_file_id == file_id)
            .order_by(
                TranscriptSegment.start_time, TranscriptSegment.end_time, TranscriptSegment.id
            )
        )
        .scalars()
        .all()
    )
