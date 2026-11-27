"""Attaching one tag to one file and detaching it again.

The smallest write units of the tag plane, shared by the attach/detach routes and the bulk
rail. Neither commits; both refuse a file under a hold before touching anything.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.tag import FileTag
from app.models.tag import Tag
from app.services.hold_guard import assert_content_mutable

_MANUAL = "manual"


def _link(db: Session, file_id: int, tag_id: int) -> FileTag | None:
    return db.scalars(
        select(FileTag).where(FileTag.media_file_id == file_id, FileTag.tag_id == tag_id)
    ).first()


def add_file_tag(db: Session, file_id: int, tag_id: int) -> bool:
    """Attach the tag to the file as a manual association.

    Returns:
        True when the association was added, False when the file already carried the tag.

    Raises:
        HoldRefusedError: The file is under a hold.
    """
    assert_content_mutable(db, [file_id])
    if _link(db, file_id, tag_id) is not None:
        return False
    db.add(FileTag(media_file_id=file_id, tag_id=tag_id, source=_MANUAL))
    return True


def remove_file_tag(db: Session, file_id: int, tag_id: int) -> bool:
    """Detach the tag from the file; the tag itself is kept.

    Returns:
        True when an association was removed, False when there was none.

    Raises:
        HoldRefusedError: The file is under a hold.
    """
    assert_content_mutable(db, [file_id])
    link = _link(db, file_id, tag_id)
    if link is None:
        return False
    db.delete(link)
    return True


def attached_tag_named(db: Session, file_id: int, name: str) -> Tag | None:
    """The tag on the file whose stored name is exactly ``name`` (lowest id first)."""
    return db.scalars(
        select(Tag)
        .join(FileTag, FileTag.tag_id == Tag.id)
        .where(FileTag.media_file_id == file_id, Tag.name == name)
        .order_by(Tag.id)
        .limit(1)
    ).first()
