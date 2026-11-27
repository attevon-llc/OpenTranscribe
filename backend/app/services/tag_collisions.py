"""Reading the tag vocabulary: lists, usage counts, collision clusters and per-tag files.

Tags that normalize to the same name are *collisions*; each cluster names the member a merge
should keep and lists merely similar names as suggestions. Everything here reads, except the
repair of a stale stored normalization that the collision-aware reads run first.
"""

from __future__ import annotations

import difflib
import logging
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from dataclasses import field
from uuid import UUID

from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.constants import FUZZY_MATCH_THRESHOLD
from app.core.tenancy import UNSCOPED
from app.core.tenancy import OrgScope
from app.models.media import MediaFile
from app.models.tag import FileTag
from app.models.tag import Tag
from app.services.file_availability import exclude_unavailable
from app.services.hidden_media_service import apply_hidden_mode
from app.services.tag_scope import accessible_file_ids_subquery
from app.services.tag_scope import owned_or_system
from app.services.tag_scope import system_tag
from app.services.tag_scope import tag_ownership
from app.services.tag_scope import visible_to
from app.services.tag_service import normalize_tag_name

logger = logging.getLogger(__name__)

SCOPE_ALL = "all"
TAG_SCOPES = (SCOPE_ALL, "mine", "system", "shared_with_me")


@dataclass(frozen=True)
class TagListEntry:
    uuid: UUID
    name: str
    source: str | None
    usage_count: int
    ownership: str = "mine"


@dataclass(frozen=True)
class TagClusterMember:
    uuid: UUID
    name: str
    source: str | None
    usage_count: int
    suggested_survivor: bool
    ownership: str = "mine"


@dataclass(frozen=True)
class TagClusterSuggestion:
    uuid: UUID
    name: str
    source: str | None
    usage_count: int
    similarity: float
    ownership: str = "mine"


@dataclass
class TagCollisionCluster:
    normalized_name: str
    members: list[TagClusterMember] = field(default_factory=list)
    suggested_survivor_uuid: UUID | None = None
    suggestions: list[TagClusterSuggestion] = field(default_factory=list)


# --- usage ---------------------------------------------------------------------------------


def accessible_usage_counts(
    db: Session, *, user_id: int, organization_id: OrgScope = UNSCOPED
) -> dict[int, int]:
    """For each tag, the number of distinct files the caller can open that carry it.

    Tags no accessible file carries are absent.
    """
    openable = select(accessible_file_ids_subquery(db, user_id, organization_id))
    rows = db.execute(
        select(FileTag.tag_id, func.count(func.distinct(FileTag.media_file_id)))
        .where(FileTag.tag_id.is_not(None), FileTag.media_file_id.in_(openable))
        .group_by(FileTag.tag_id)
    )
    return {int(tag_id): int(count) for tag_id, count in rows}


# --- normalization repair and collisions ---------------------------------------------------


def refresh_stored_normalization(db: Session, *, user_id: int, organization_id: int | None) -> int:
    """Correct every visible tag whose stored normalized name is missing or stale.

    Commits when it changed anything (this runs from GET requests, and repairs system tags for
    any caller).

    Returns:
        The number of tags corrected.
    """
    corrected = 0
    for tag in db.scalars(select(Tag).where(owned_or_system(user_id, organization_id))):
        wanted = normalize_tag_name(tag.name)
        if tag.normalized_name != wanted:
            tag.normalized_name = wanted
            corrected += 1
    if corrected:
        db.flush()
        db.commit()
        logger.info("Repaired the stored normalization of %d tags", corrected)
    return corrected


def _load_groups(
    db: Session, user_id: int, organization_id: int | None
) -> tuple[list[Tag], dict[str, list[Tag]]]:
    """All visible-for-resolution tags, and those sharing a normalized name (2 or more)."""
    refresh_stored_normalization(db, user_id=user_id, organization_id=organization_id)
    tags = list(
        db.scalars(select(Tag).where(owned_or_system(user_id, organization_id)).order_by(Tag.id))
    )
    groups: dict[str, list[Tag]] = defaultdict(list)
    for tag in tags:
        form = tag.normalized_name or ""
        if form:
            groups[form].append(tag)
    return tags, {form: members for form, members in groups.items() if len(members) > 1}


def colliding_tag_ids(db: Session, *, user_id: int, organization_id: int | None) -> set[int]:
    """Ids of every tag that shares its normalized name with another."""
    _, groups = _load_groups(db, user_id, organization_id)
    return {tag.id for members in groups.values() for tag in members}


def find_tag_collisions(
    db: Session,
    *,
    user_id: int,
    organization_id: int | None,
    threshold: float = FUZZY_MATCH_THRESHOLD,
) -> list[TagCollisionCluster]:
    """Clusters of tags with the same normalized name, with a suggested survivor each.

    The survivor is the most used member (then by name, then id). Similar but distinct names
    are offered as suggestions, closest first.
    """
    tags, groups = _load_groups(db, user_id, organization_id)
    if not groups:
        return []
    usage = accessible_usage_counts(db, user_id=user_id, organization_id=organization_id)

    def used(tag: Tag) -> int:
        return usage.get(tag.id, 0)

    clusters: list[TagCollisionCluster] = []
    for form in sorted(groups):
        members = sorted(groups[form], key=lambda t: (-used(t), t.name, t.id))
        member_ids = {tag.id for tag in members}
        near: list[tuple[float, Tag]] = []
        for other in tags:
            other_form = other.normalized_name or ""
            if other.id in member_ids or not other_form or other_form == form:
                continue
            ratio = difflib.SequenceMatcher(None, form, other_form).ratio()
            if ratio >= threshold:
                near.append((ratio, other))
        near.sort(key=lambda pair: (-pair[0], -used(pair[1]), pair[1].name, pair[1].id))
        clusters.append(
            TagCollisionCluster(
                normalized_name=form,
                members=[
                    TagClusterMember(
                        tag.uuid,
                        tag.name,
                        tag.source,
                        used(tag),
                        suggested_survivor=index == 0,
                        ownership=tag_ownership(tag, user_id),
                    )
                    for index, tag in enumerate(members)
                ],
                suggested_survivor_uuid=members[0].uuid,
                suggestions=[
                    TagClusterSuggestion(
                        tag.uuid,
                        tag.name,
                        tag.source,
                        used(tag),
                        round(ratio, 4),
                        tag_ownership(tag, user_id),
                    )
                    for ratio, tag in near
                ],
            )
        )
    return clusters


# --- lists ---------------------------------------------------------------------------------


def list_tags_filtered(
    db: Session,
    *,
    user_id: int,
    organization_id: int | None,
    unused: bool = False,
    colliding: bool = False,
    scope: str = SCOPE_ALL,
) -> list[TagListEntry]:
    """The tags the caller can see, most used first.

    Args:
        db: Session.
        user_id: The caller.
        organization_id: The request tenant.
        unused: Only tags no accessible file carries.
        colliding: Only tags that share a normalized name with another.
        scope: ``all``, ``mine``, ``system`` or ``shared_with_me``.

    Raises:
        ValueError: ``scope`` is not one of :data:`TAG_SCOPES`.
    """
    if scope not in TAG_SCOPES:
        raise ValueError(f"unknown tag scope {scope!r}")
    # The colliding set may commit a repair, which expires loaded rows: compute it first.
    clashing = (
        colliding_tag_ids(db, user_id=user_id, organization_id=organization_id)
        if colliding
        else None
    )
    query = select(Tag).where(visible_to(db, user_id, organization_id))
    if scope == "mine":
        query = query.where(Tag.user_id == user_id)
    elif scope == "system":
        query = query.where(system_tag())
    elif scope == "shared_with_me":
        query = query.where(~system_tag(), Tag.user_id.is_distinct_from(user_id))

    usage = accessible_usage_counts(db, user_id=user_id, organization_id=organization_id)
    entries = [
        TagListEntry(
            tag.uuid,
            tag.name,
            tag.source,
            usage.get(tag.id, 0),
            tag_ownership(tag, user_id),
        )
        for tag in db.scalars(query)
        if (not unused or usage.get(tag.id, 0) == 0) and (clashing is None or tag.id in clashing)
    ]
    entries.sort(key=lambda entry: (-entry.usage_count, entry.name))
    return entries


def list_unused_tag_rows(db: Session, *, user_id: int, organization_id: int | None) -> list[Tag]:
    """Tags of the tenant (and system tags) that no file the caller can open carries."""
    openable = select(accessible_file_ids_subquery(db, user_id, organization_id))
    in_use = (
        select(FileTag.id)
        .where(FileTag.tag_id == Tag.id, FileTag.media_file_id.in_(openable))
        .exists()
    )
    return list(
        db.scalars(
            select(Tag).where(owned_or_system(user_id, organization_id), ~in_use).order_by(Tag.name)
        )
    )


def tags_on_files(
    db: Session,
    file_ids: Iterable[int],
    *,
    user_id: int,
    organization_id: OrgScope = UNSCOPED,
) -> list[tuple[Tag, int]]:
    """The tags carried by the given files, with how many of them carry each.

    Only files the caller can open count. Ordered by that count, then name.
    """
    wanted = list(file_ids)
    if not wanted:
        return []
    openable = select(accessible_file_ids_subquery(db, user_id, organization_id))
    carried = func.count(func.distinct(FileTag.media_file_id))
    rows = db.execute(
        select(Tag, carried)
        .join(FileTag, FileTag.tag_id == Tag.id)
        .where(FileTag.media_file_id.in_(wanted), FileTag.media_file_id.in_(openable))
        .group_by(Tag.id)
        .order_by(carried.desc(), Tag.name)
    )
    return [(tag, int(count)) for tag, count in rows]


def files_for_tag(
    db: Session,
    tag_id: int,
    *,
    user_id: int,
    organization_id: OrgScope = UNSCOPED,
    limit: int = 50,
    include_quarantined: bool = False,
    hidden: str = "exclude",
) -> tuple[list[MediaFile], int]:
    """The files carrying a tag that the caller can open, newest first, plus the true total."""
    openable = select(accessible_file_ids_subquery(db, user_id, organization_id))
    query = db.query(MediaFile).filter(
        MediaFile.id.in_(select(FileTag.media_file_id).where(FileTag.tag_id == tag_id)),
        MediaFile.id.in_(openable),
    )
    query = exclude_unavailable(query, include_quarantined=include_quarantined)
    query = apply_hidden_mode(query, user_id, hidden)
    total = query.count()
    files = (
        query.order_by(MediaFile.upload_time.desc().nulls_last(), MediaFile.id.desc())
        .limit(limit)
        .all()
    )
    return files, total
