"""Row lookups behind the transcript-segment speaker routes.

Plain ``Session`` helpers; none of them commits or flushes.
"""

from __future__ import annotations

from sqlalchemy import exists
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.transcript_segment import TranscriptSegment


def count_speaker_segments(db: Session, speaker_id: int) -> int:
    """How many transcript segments are still attributed to a speaker."""
    return db.query(TranscriptSegment).filter(TranscriptSegment.speaker_id == speaker_id).count()


def get_speaker(db: Session, speaker_id: int) -> Speaker | None:
    """One speaker by primary key, or None."""
    return db.query(Speaker).filter(Speaker.id == speaker_id).first()


def get_segment_media_file(db: Session, media_file_id: int) -> MediaFile | None:
    """The media file a segment belongs to, or None when it is gone."""
    return db.query(MediaFile).filter(MediaFile.id == media_file_id).first()


def file_has_transcript(db: Session, file_id: int) -> bool:
    """Whether the file has at least one transcript segment, as one ``EXISTS``.

    Not ``bool(media_file.transcript_segments)``: that lazy-loads every column of every
    segment to answer a yes/no question (concurrency audit L7).
    """
    return bool(db.query(exists().where(TranscriptSegment.media_file_id == file_id)).scalar())


def files_with_transcript(db: Session, file_ids: list[int]) -> set[int]:
    """The ids among ``file_ids`` that have at least one transcript segment, in one query."""
    if not file_ids:
        return set()
    rows = (
        db.query(TranscriptSegment.media_file_id)
        .filter(TranscriptSegment.media_file_id.in_(file_ids))
        .distinct()
    )
    return {int(row[0]) for row in rows}
