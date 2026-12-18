"""Statements behind the analytics service: the segments with their speakers.

The media file and the stored analytics row come from ``file_route_queries``.
Every function takes the caller's ``Session`` and none commits.
"""

from __future__ import annotations

from sqlalchemy.orm import Session
from sqlalchemy.orm import selectinload

from app.models.transcript_segment import TranscriptSegment


def segments_for_analytics(db: Session, media_file_id: int) -> list[TranscriptSegment]:
    """The file's segments in time order with each speaker loaded in one extra statement.

    Analytics read every segment's speaker name, so the speakers are loaded with
    ``selectinload`` rather than one lazy load per segment
    (https://docs.sqlalchemy.org/en/20/orm/queryguide/relationships.html#selectin-eager-loading).
    """
    return (
        db.query(TranscriptSegment)
        .options(selectinload(TranscriptSegment.speaker))
        .filter(TranscriptSegment.media_file_id == media_file_id)
        .order_by(
            TranscriptSegment.start_time,
            TranscriptSegment.end_time,
            TranscriptSegment.id,
        )
        .all()
    )
