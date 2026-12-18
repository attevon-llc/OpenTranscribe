"""The statements behind the bulk tag rail (``tag_bulk``). Nothing here commits."""

from __future__ import annotations

from collections.abc import Collection
from typing import Any
from typing import cast
from uuid import UUID

from sqlalchemy import CursorResult
from sqlalchemy import delete
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.models.sharing import TagShare
from app.models.tag import FileTag
from app.models.tag import Tag


def media_file_by_id(db: Session, file_id: int) -> MediaFile | None:
    """The file row, or None."""
    return db.get(MediaFile, file_id)


def file_organization_id(db: Session, file_id: int) -> int | None:
    """The organization the file belongs to (None: personal, or no such file)."""
    return db.scalar(select(MediaFile.organization_id).where(MediaFile.id == file_id))


def delete_tag_if_unused(db: Session, tag_id: int) -> int:
    """Delete the tag when no file carries it and nobody is granted it; return rows deleted."""
    on_a_file = select(FileTag.id).where(FileTag.tag_id == Tag.id).exists()
    shared = select(TagShare.id).where(TagShare.tag_id == Tag.id).exists()
    outcome = cast(
        "CursorResult[Any]",
        db.execute(
            delete(Tag).where(Tag.id == tag_id, ~on_a_file, ~shared),
            execution_options={"synchronize_session": "fetch"},
        ),
    )
    return int(outcome.rowcount or 0)


def file_ids_by_uuid(db: Session, file_uuids: Collection[UUID]) -> dict[UUID, int]:
    """Internal ids for public ids; unknown ids are absent."""
    rows = db.execute(
        select(MediaFile.uuid, MediaFile.id).where(MediaFile.uuid.in_(list(file_uuids)))
    )
    return dict(rows.tuples().all())
