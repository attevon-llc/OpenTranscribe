"""The reads behind :class:`~app.services.tags.tag_catalog.TagCatalog`.

Every count and list is bounded to the files the caller can open
(:func:`~app.services.tags.tag_scope_queries.openable_file_ids`). Nothing here commits.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.models.tag import FileTag
from app.models.tag import Tag
from app.services.files.file_availability import exclude_unavailable
from app.services.files.hidden_media_service import apply_hidden_mode
from app.services.tags.tag_scope import TagScope
from app.services.tags.tag_scope import owned_or_system
from app.services.tags.tag_scope import system_tag
from app.services.tags.tag_scope_queries import openable_file_ids
from app.services.tags.tag_scope_queries import visible_to

TagKind = Literal["all", "mine", "system", "shared_with_me"]


def usage_counts(db: Session, scope: TagScope) -> dict[int, int]:
    """Per tag id, how many distinct files the caller can open carry it (absent = none)."""
    rows = db.execute(
        select(FileTag.tag_id, func.count(func.distinct(FileTag.media_file_id)))
        .where(
            FileTag.tag_id.is_not(None),
            FileTag.media_file_id.in_(openable_file_ids(db, scope)),
        )
        .group_by(FileTag.tag_id)
    )
    return {int(tag_id): int(count) for tag_id, count in rows}


def visible_tags(db: Session, scope: TagScope, kind: TagKind) -> list[Tag]:
    """Every tag the caller can see, narrowed to one ownership kind (``all`` is no narrowing)."""
    query = select(Tag).where(visible_to(db, scope.user_id, scope.organization_id))
    if kind == "mine":
        query = query.where(Tag.user_id == scope.user_id)
    elif kind == "system":
        query = query.where(system_tag())
    elif kind == "shared_with_me":
        query = query.where(~system_tag(), Tag.user_id.is_distinct_from(scope.user_id))
    return list(db.scalars(query))


def unused_tags(db: Session, scope: TagScope) -> list[Tag]:
    """The tenant's and the system's tags no file the caller can open carries, by name."""
    on_open_file = (
        select(FileTag.id)
        .where(
            FileTag.tag_id == Tag.id,
            FileTag.media_file_id.in_(openable_file_ids(db, scope)),
        )
        .exists()
    )
    reach = owned_or_system(scope.user_id, scope.organization_id)
    query = select(Tag).where(reach, ~on_open_file).order_by(Tag.name, Tag.id)
    return list(db.scalars(query))


def tags_on_files(db: Session, scope: TagScope, file_ids: Sequence[int]) -> list[tuple[Tag, int]]:
    """The tags a selection carries with, per tag, how many of its openable files carry it.

    Ordered by that count (most first), then name.
    """
    carrying = func.count(func.distinct(FileTag.media_file_id))
    rows = db.execute(
        select(Tag, carrying)
        .join(FileTag, FileTag.tag_id == Tag.id)
        .where(
            FileTag.media_file_id.in_(list(file_ids)),
            FileTag.media_file_id.in_(openable_file_ids(db, scope)),
        )
        .group_by(Tag.id)
        .order_by(carrying.desc(), Tag.name, Tag.id)
    )
    return [(tag, int(count)) for tag, count in rows]


def newest_tagged_files(
    db: Session,
    scope: TagScope,
    tag_id: int,
    *,
    limit: int,
    include_quarantined: bool,
    hidden: str,
) -> tuple[int, list[MediaFile]]:
    """The total of the caller's openable files carrying the tag, and the newest ``limit``."""
    query = db.query(MediaFile).filter(
        MediaFile.id.in_(select(FileTag.media_file_id).where(FileTag.tag_id == tag_id)),
        MediaFile.id.in_(openable_file_ids(db, scope)),
    )
    query = exclude_unavailable(query, include_quarantined=include_quarantined)
    query = apply_hidden_mode(query, scope.user_id, hidden)
    total = query.count()
    newest = query.order_by(MediaFile.upload_time.desc().nulls_last(), MediaFile.id.desc())
    return total, newest.limit(limit).all()
