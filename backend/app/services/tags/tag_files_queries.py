"""The statements behind putting a tag on a file and taking it off (``tag_files``)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.tag import FileTag
from app.models.tag import Tag


def association(db: Session, file_id: int, tag_id: int) -> FileTag | None:
    """The link between the file and the tag, or None."""
    query = select(FileTag).where(FileTag.media_file_id == file_id, FileTag.tag_id == tag_id)
    return db.scalars(query).first()


def attached_tag_named(db: Session, file_id: int, name: str) -> Tag | None:
    """The tag on the file whose stored name is exactly ``name`` (lowest id first)."""
    return db.scalars(
        select(Tag)
        .join(FileTag, FileTag.tag_id == Tag.id)
        .where(FileTag.media_file_id == file_id, Tag.name == name)
        .order_by(Tag.id)
        .limit(1)
    ).first()
