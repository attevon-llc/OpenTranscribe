"""Tags that fold to the same name: repairing the stored form and clustering the duplicates.

Rows whose names fold alike are *collisions*. Each cluster names the member a merge should
keep (the most used) and offers merely similar names as suggestions. The only write is the
repair of a stale stored folded name, which runs before any collision is computed.
"""

from __future__ import annotations

import difflib
import logging
from collections import defaultdict
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.tag import Tag
from app.schemas.tag import TagClusterMember
from app.schemas.tag import TagClusterSuggestion
from app.schemas.tag import TagCollisionCluster
from app.services.tags.tag_scope import TagScope
from app.services.tags.tag_scope import TagWriteRights
from app.services.tags.tag_scope import owned_or_system
from app.services.tags.tag_service import normalize_tag_name

logger = logging.getLogger(__name__)


def repair_stored_forms(db: Session, scope: TagScope) -> int:
    """Recompute the stored folded name of every tag in reach whose value is missing or stale.

    Commits when anything changed: this runs from GET requests, and repairs system tags
    whoever the caller is.

    Returns:
        How many tags were corrected.
    """
    stale = 0
    for tag in db.scalars(select(Tag).where(owned_or_system(scope.user_id, scope.organization_id))):
        form = normalize_tag_name(tag.name)
        if tag.normalized_name != form:
            tag.normalized_name = form
            stale += 1
    if stale:
        db.flush()
        db.commit()
        logger.info("Repaired the stored normalization of %d tags", stale)
    return stale


class _Vocabulary:
    """The tags in reach, after the repair, by id, and their collision groups (2 or more)."""

    def __init__(self, db: Session, scope: TagScope) -> None:
        repair_stored_forms(db, scope)
        reach = owned_or_system(scope.user_id, scope.organization_id)
        self.tags = list(db.scalars(select(Tag).where(reach).order_by(Tag.id)))
        by_form: dict[str, list[Tag]] = defaultdict(list)
        for tag in self.tags:
            if tag.normalized_name:
                by_form[tag.normalized_name].append(tag)
        self.groups = {form: rows for form, rows in by_form.items() if len(rows) > 1}


def colliding_ids(db: Session, scope: TagScope) -> set[int]:
    """Ids of every tag that shares its folded name with another."""
    return {tag.id for rows in _Vocabulary(db, scope).groups.values() for tag in rows}


def collision_clusters(
    db: Session,
    rights: TagWriteRights,
    usage: Callable[[], dict[int, int]],
    threshold: float,
) -> list[TagCollisionCluster]:
    """One cluster per folded name shared by two or more tags, in folded-name order.

    Members are ordered most used first (then name, id); the first is the suggested
    survivor. Suggestions are other tags whose folded names are at least ``threshold``
    similar, closest first.

    Args:
        db: Session.
        rights: The caller, for ownership and write rights on every row.
        usage: Loads accessible usage counts by tag id; only called when a cluster exists.
        threshold: Minimum similarity ratio for a suggestion.
    """
    vocabulary = _Vocabulary(db, rights.scope)
    if not vocabulary.groups:
        return []
    counts = usage()

    def used(tag: Tag) -> int:
        return counts.get(tag.id, 0)

    clusters: list[TagCollisionCluster] = []
    for form in sorted(vocabulary.groups):
        members = sorted(vocabulary.groups[form], key=lambda tag: (-used(tag), tag.name, tag.id))
        member_ids = {tag.id for tag in members}
        near: list[tuple[float, Tag]] = []
        for other in vocabulary.tags:
            other_form = other.normalized_name
            if other.id in member_ids or not other_form or other_form == form:
                continue
            ratio = difflib.SequenceMatcher(None, form, other_form).ratio()
            if ratio >= threshold:
                near.append((ratio, other))
        near.sort(key=lambda hit: (-hit[0], -used(hit[1]), hit[1].name, hit[1].id))
        clusters.append(
            TagCollisionCluster(
                normalized_name=form,
                suggested_survivor_uuid=members[0].uuid,
                members=[
                    TagClusterMember(
                        **rights.label(tag).model_dump(),
                        usage_count=used(tag),
                        suggested_survivor=position == 0,
                    )
                    for position, tag in enumerate(members)
                ],
                suggestions=[
                    TagClusterSuggestion(
                        **rights.label(tag).model_dump(),
                        usage_count=used(tag),
                        similarity=round(ratio, 4),
                    )
                    for ratio, tag in near
                ],
            )
        )
    return clusters
