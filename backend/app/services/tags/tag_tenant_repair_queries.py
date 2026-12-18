"""The statements behind the cross-tenant ``file_tag`` repair (``tag_tenant_repair``).

Nothing here commits.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import NamedTuple

from sqlalchemy import not_
from sqlalchemy import tuple_
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.models.tag import FileTag
from app.models.tag import Tag
from app.services.tags.tag_scope import system_tag


def find_tag(db: Session, name: str, org_id: int | None, owner_id: int | None) -> Tag | None:
    """The lowest-id tag called ``name`` in the organization, or among the owner's personal tags."""
    query = db.query(Tag).filter(Tag.name == name)
    if org_id is not None:
        query = query.filter(Tag.organization_id == org_id)
    else:
        query = query.filter(Tag.organization_id.is_(None), Tag.user_id == owner_id)
    target: Tag | None = query.order_by(Tag.id).first()
    return target


class StrayLink(NamedTuple):
    """One association whose tag is another tenant's than its file's."""

    link: FileTag
    tag: Tag
    file_id: int
    file_organization_id: int | None
    file_owner_id: int


def stray_links(db: Session, after_id: int, limit: int) -> list[StrayLink]:
    """The next ``limit`` stray associations (``file_tag.id`` above ``after_id``).

    A stray is a non-system tag whose organization differs from its file's.
    """
    rows = (
        db.query(FileTag, Tag, MediaFile.id, MediaFile.organization_id, MediaFile.user_id)
        .join(Tag, FileTag.tag_id == Tag.id)
        .join(MediaFile, FileTag.media_file_id == MediaFile.id)
        .filter(
            FileTag.id > after_id,
            not_(system_tag()),
            Tag.organization_id.is_distinct_from(MediaFile.organization_id),
        )
        .order_by(FileTag.id)
        .limit(limit)
        .all()
    )
    return [StrayLink(link, tag, fid, org, int(owner)) for link, tag, fid, org, owner in rows]


def links_for_pairs(
    db: Session, pairs: Collection[tuple[int, int]]
) -> dict[tuple[int, int], FileTag]:
    """The associations for these ``(file id, tag id)`` pairs, keyed by pair."""
    if not pairs:
        return {}
    found = db.query(FileTag).filter(tuple_(FileTag.media_file_id, FileTag.tag_id).in_(list(pairs)))
    return {
        (link.media_file_id, link.tag_id): link
        for link in found
        if link.media_file_id is not None and link.tag_id is not None
    }
