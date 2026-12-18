"""Statements behind the ingest artifacts (facts, digest, keyphrases) and the recorded date.

One statement per function, the session first, nothing commits.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm import joinedload

from app.models.file_facts import FileFacts
from app.models.media import MediaFile
from app.models.media import TranscriptSegment
from app.models.speaker import Speaker


def opening_segment_texts(db: Session, file_id: int, limit: int) -> list[str | None]:
    """The text of the first ``limit`` turns of a file, in ``(start, end, id)`` order."""
    return list(
        db.scalars(
            select(TranscriptSegment.text)
            .where(TranscriptSegment.media_file_id == file_id)
            .order_by(
                TranscriptSegment.start_time, TranscriptSegment.end_time, TranscriptSegment.id
            )
            .limit(limit)
        ).all()
    )


def get_media_file(db: Session, file_id: int) -> MediaFile | None:
    """The file row, or ``None`` when it is gone."""
    return db.scalars(select(MediaFile).where(MediaFile.id == file_id)).first()


def segments_with_speaker(db: Session, file_id: int) -> list[TranscriptSegment]:
    """Every segment of a file with its speaker loaded, in ``(start, end, id)`` order."""
    return list(
        db.scalars(
            select(TranscriptSegment)
            .options(joinedload(TranscriptSegment.speaker))
            .where(TranscriptSegment.media_file_id == file_id)
            .order_by(
                TranscriptSegment.start_time, TranscriptSegment.end_time, TranscriptSegment.id
            )
        )
        .unique()
        .all()
    )


def speakers_of_file(db: Session, file_id: int) -> list[Speaker]:
    """Every speaker row of a file."""
    return list(
        db.scalars(
            select(Speaker).where(Speaker.media_file_id == file_id).order_by(Speaker.id)
        ).all()
    )


def facts_of_file(db: Session, file_id: int) -> FileFacts | None:
    """The file's facts row (``media_file_id`` is unique), or ``None``."""
    return db.scalars(select(FileFacts).where(FileFacts.media_file_id == file_id)).first()
