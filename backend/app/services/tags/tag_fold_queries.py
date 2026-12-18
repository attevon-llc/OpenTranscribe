"""The statements behind folding tags into one another (``tag_fold``). Nothing here commits."""

from __future__ import annotations

from collections.abc import Collection
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.sharing import TagShare
from app.models.tag import FileTag
from app.models.tag import Tag


def lock_tags(db: Session, tag_ids: Iterable[int]) -> dict[int, Tag]:
    """Lock the rows in id order and return them by id; ids that no longer exist are absent.

    Pending changes are flushed first and loaded instances refreshed, so the rows returned
    are what is stored, including the caller's own unflushed edits.
    """
    ordered = sorted({int(tag_id) for tag_id in tag_ids})
    if not ordered:
        return {}
    db.flush()
    locking = (
        select(Tag)
        .where(Tag.id.in_(ordered))
        .order_by(Tag.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return {row.id: row for row in db.scalars(locking)}


def files_carrying(db: Session, tag_ids: Iterable[int]) -> list[int]:
    """The files that carry any of the tags, each once, in association order."""
    wanted = list(tag_ids)
    if not wanted:
        return []
    links = select(FileTag.media_file_id).where(
        FileTag.tag_id.in_(wanted), FileTag.media_file_id.is_not(None)
    )
    carriers = db.scalars(links.order_by(FileTag.id))
    return list(dict.fromkeys(int(file_id) for file_id in carriers if file_id is not None))


def files_by_tag(db: Session, tag_ids: Collection[int]) -> dict[int, list[int]]:
    """Per tag, the files that carry it, each once, in association order (absent = none)."""
    rows = db.execute(
        select(FileTag.tag_id, FileTag.media_file_id)
        .where(FileTag.tag_id.in_(list(tag_ids)), FileTag.media_file_id.is_not(None))
        .order_by(FileTag.id)
    )
    files: dict[int, dict[int, None]] = {}
    for tag_id, file_id in rows:
        files.setdefault(int(tag_id), {})[int(file_id)] = None
    return {tag_id: list(ids) for tag_id, ids in files.items()}


def links_of_tags(db: Session, tag_ids: Collection[int]) -> list[FileTag]:
    """Every association of the tags, in association order."""
    return list(
        db.scalars(select(FileTag).where(FileTag.tag_id.in_(list(tag_ids))).order_by(FileTag.id))
    )


def links_of_tag_on_files(db: Session, tag_id: int, file_ids: Collection[int]) -> list[FileTag]:
    """The tag's associations with these files."""
    existing = select(FileTag).where(
        FileTag.tag_id == tag_id, FileTag.media_file_id.in_(list(file_ids))
    )
    return list(db.scalars(existing))


def shares_of_tag(db: Session, tag_id: int) -> list[TagShare]:
    """The grants on one tag."""
    return list(db.scalars(select(TagShare).where(TagShare.tag_id == tag_id)))


def shares_of_tags(db: Session, tag_ids: Collection[int]) -> list[TagShare]:
    """The grants on any of the tags, in grant order."""
    incoming = select(TagShare).where(TagShare.tag_id.in_(list(tag_ids)))
    return list(db.scalars(incoming.order_by(TagShare.id)))
