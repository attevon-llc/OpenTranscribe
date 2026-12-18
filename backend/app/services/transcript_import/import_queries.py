"""Statements the transcript importer and the eval injector write through.

One statement per function, the session first, nothing commits or flushes.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any
from uuid import UUID

from sqlalchemy import delete
from sqlalchemy import insert
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.transcript_segment import TranscriptSegment


def media_file_by_uuid(db: Session, file_uuid: UUID) -> MediaFile | None:
    """The file row with this public id, or ``None`` (``media_file.uuid`` is unique)."""
    return db.execute(select(MediaFile).where(MediaFile.uuid == file_uuid)).scalar_one_or_none()


def speakers_by_label(
    db: Session, user_id: int, media_file_id: int, labels: Collection[str]
) -> dict[str, Speaker]:
    """The file's existing speakers named in ``labels``, keyed by name, in ONE statement.

    ``UNIQUE(user_id, media_file_id, name)`` makes each name at most one row.
    """
    rows = db.scalars(
        select(Speaker).where(
            Speaker.user_id == user_id,
            Speaker.media_file_id == media_file_id,
            Speaker.name.in_(list(labels)),
        )
    ).all()
    return {str(speaker.name): speaker for speaker in rows}


def replace_segments(db: Session, media_file_id: int, segment_rows: list[dict[str, Any]]) -> None:
    """Delete a file's segments, then bulk insert ``segment_rows`` (the pipeline's own shape)."""
    db.execute(delete(TranscriptSegment).where(TranscriptSegment.media_file_id == media_file_id))
    if segment_rows:
        db.execute(insert(TranscriptSegment), segment_rows)
