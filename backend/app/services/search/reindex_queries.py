"""Reads behind the reindex dispatch and scope, the index inputs and the summary plane.

One statement per function, the session first, nothing commits.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any
from uuid import UUID

from sqlalchemy import exists
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.tag import FileTag
from app.models.tag import Tag
from app.models.transcript_segment import TranscriptSegment


def completed_owner_ids(db: Session) -> list[int]:
    """The distinct owners of at least one COMPLETED file, in id order."""
    return [
        int(i)
        for i in db.scalars(
            select(MediaFile.user_id)
            .where(MediaFile.status == FileStatus.COMPLETED)
            .distinct()
            .order_by(MediaFile.user_id)
        )
    ]


def file_identity(
    db: Session, *, file_id: int | None, file_uuid: str | UUID | None
) -> tuple[int, str, int] | None:
    """``(id, uuid, owner id)`` of one file, found by its id or (when ``file_id`` is None) uuid."""
    key = MediaFile.id == file_id if file_id is not None else MediaFile.uuid == file_uuid
    row = db.execute(select(MediaFile.id, MediaFile.uuid, MediaFile.user_id).where(key)).first()
    return None if row is None else (int(row[0]), str(row[1]), int(row[2]))


def completed_owner_and_uuid(db: Session, file_uuids: Collection[str]) -> list[Any]:
    """``(user_id, uuid)`` of the COMPLETED files among ``file_uuids``."""
    return list(
        db.execute(
            select(MediaFile.user_id, MediaFile.uuid)
            .where(MediaFile.uuid.in_(list(file_uuids)), MediaFile.status == FileStatus.COMPLETED)
            .order_by(MediaFile.id)
        ).all()
    )


def indexable_owner_and_uuid(db: Session) -> list[Any]:
    """``(user_id, uuid)`` of every COMPLETED file that holds at least one transcript segment."""
    has_segments = exists(
        select(TranscriptSegment.id).where(TranscriptSegment.media_file_id == MediaFile.id)
    )
    return list(
        db.execute(
            select(MediaFile.user_id, MediaFile.uuid)
            .where(MediaFile.status == FileStatus.COMPLETED, has_segments)
            .order_by(MediaFile.id)
        ).all()
    )


def tag_names_of_file(db: Session, file_id: int) -> list[str]:
    """The names of the tags on a file, in name order."""
    return [
        str(name)
        for name in db.scalars(
            select(Tag.name)
            .join(FileTag, FileTag.tag_id == Tag.id)
            .where(FileTag.media_file_id == file_id)
            .order_by(Tag.name)
        )
    ]


def get_media_file(db: Session, file_id: int) -> MediaFile | None:
    """The file row, or ``None``."""
    return db.scalars(select(MediaFile).where(MediaFile.id == file_id)).first()
