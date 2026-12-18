"""Putting one tag on one file and taking it off again.

The smallest write units of the tag plane: the attach/detach routes, the bulk rail and
auto-labelling all go through them. Neither commits.
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.savepoint import isolated
from app.models.tag import FileTag
from app.models.tag import Tag
from app.services.holds.hold_guard import assert_content_mutable

logger = logging.getLogger(__name__)


def _association(db: Session, file_id: int, tag_id: int) -> FileTag | None:
    query = select(FileTag).where(FileTag.media_file_id == file_id, FileTag.tag_id == tag_id)
    return db.scalars(query).first()


def attach(
    db: Session,
    file_id: int,
    tag_id: int,
    *,
    source: str,
    confidence: float | None = None,
    enforce_hold: bool = True,
) -> bool:
    """Put the tag on the file unless it is already there.

    The insert runs in a savepoint: when a concurrent request links the same pair first, the
    unique index refuses this row, only the savepoint is rolled back and the call reports
    that nothing was added.

    Args:
        db: Session.
        file_id: The file.
        tag_id: The tag.
        source: Origin recorded on the association (manual, auto_ai, ...).
        confidence: The model's confidence, for an AI suggestion.
        enforce_hold: Refuse a held file. Auto-labelling passes False: it already skipped a
            frozen file, and a file held while its first run is still in flight finishes
            that run (``hold_guard.frozen_states``).

    Returns:
        True when this call added the association.

    Raises:
        HoldRefusedError: ``enforce_hold`` and the file is under a hold.
    """
    if enforce_hold:
        assert_content_mutable(db, [file_id])
    if _association(db, file_id, tag_id) is not None:
        return False
    link = FileTag(media_file_id=file_id, tag_id=tag_id, source=source, ai_confidence=confidence)

    def insert() -> None:
        db.add(link)
        db.flush()

    try:
        isolated(db, insert)
    except IntegrityError:
        logger.debug("File %s already carries tag %s; skipped", file_id, tag_id)
        return False
    return True


def detach(db: Session, file_id: int, tag_id: int) -> bool:
    """Take the tag off the file; the tag itself is kept.

    Returns:
        True when an association was removed.

    Raises:
        HoldRefusedError: The file is under a hold.
    """
    assert_content_mutable(db, [file_id])
    link = _association(db, file_id, tag_id)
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
