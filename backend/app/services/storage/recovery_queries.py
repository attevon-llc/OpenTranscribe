"""The statements of the storage recovery backfills: the repository layer.

Every function takes the task's ``Session`` first and none commits. They are maintenance reads:
the backfill walks one user's files (or, for the duration repair, the files whose stored
duration matches their last segment end), and a file a legal hold freezes is never selected.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from sqlalchemy import ColumnElement
from sqlalchemy import Row
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.transcript_segment import TranscriptSegment
from app.services.files.file_availability import available_pred


def stored_paths(db: Session) -> list[str | None]:
    """The ``storage_path`` of every media file that has one."""
    return [row[0] for row in db.query(MediaFile.storage_path).filter(MediaFile.storage_path != "")]


def files_by_ids(db: Session, file_ids: Collection[int]) -> list[MediaFile]:
    """The media files with these primary keys (absent ids are skipped)."""
    return db.query(MediaFile).filter(MediaFile.id.in_(file_ids)).all()


def user_files_with_duration(
    db: Session, user_id: int, unfrozen: ColumnElement[bool]
) -> list[MediaFile]:
    """The user's files that have a stored duration and meet ``unfrozen`` (legal-hold predicate)."""
    return list(
        db.execute(
            select(MediaFile).where(
                MediaFile.user_id == user_id,
                MediaFile.duration.isnot(None),
                unfrozen,
            )
        )
        .scalars()
        .all()
    )


def duration_overwrite_rows(
    db: Session, user_id: int | None, tolerance_seconds: float, unfrozen: ColumnElement[bool]
) -> list[Row[Any]]:
    """Files bearing issue #969's overwrite signature; ``user_id`` narrows to one owner.

    Completed, available files meeting ``unfrozen`` whose duration is within
    ``tolerance_seconds`` of their last segment end and whose duration source was never recorded.
    """
    segment_max = (
        select(
            TranscriptSegment.media_file_id.label("media_file_id"),
            func.max(TranscriptSegment.end_time).label("max_end"),
        )
        .group_by(TranscriptSegment.media_file_id)
        .subquery()
    )
    stmt = (
        select(
            MediaFile.id,
            MediaFile.uuid,
            MediaFile.user_id,
            MediaFile.duration,
            MediaFile.storage_path,
            MediaFile.metadata_important,
        )
        .join(segment_max, segment_max.c.media_file_id == MediaFile.id)
        .where(
            MediaFile.duration_source.is_(None),
            MediaFile.status == FileStatus.COMPLETED,
            unfrozen,
            func.abs(MediaFile.duration - segment_max.c.max_end) < tolerance_seconds,
            available_pred(),
        )
    )
    if user_id is not None:
        stmt = stmt.where(MediaFile.user_id == user_id)
    return list(db.execute(stmt).all())
