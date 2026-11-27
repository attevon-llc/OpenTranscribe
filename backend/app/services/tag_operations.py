"""Changing the tag vocabulary: merge, rename, delete, promote and clean up.

Every operation receives internal ids the route has already authorized and ends by telling
the rest of the system through ``on_tags_changed``. The shared step is :func:`_fold`, which
moves everything one tag owns onto another and removes the first; merge, rename-onto-a-name
and promote are all folds. Rows are locked in id order so two operations cannot deadlock.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from dataclasses import field
from typing import Any
from typing import cast
from uuid import UUID

from sqlalchemy import ColumnElement
from sqlalchemy import CursorResult
from sqlalchemy import and_
from sqlalchemy import case
from sqlalchemy import delete
from sqlalchemy import distinct
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.constants import TAG_SOURCE_AI_ACCEPTED
from app.core.constants import TAG_SOURCE_AUTO_AI
from app.core.constants import TAG_SOURCE_MANUAL
from app.core.exceptions import OpenTranscribeError
from app.models.sharing import TagShare
from app.models.tag import FileTag
from app.models.tag import Tag
from app.services.hold_guard import assert_content_mutable
from app.services.tag_scope import accessible_file_ids_subquery
from app.services.tag_scope import is_system_tag
from app.services.tag_scope import system_tag
from app.services.tag_scope import tenant_key
from app.services.tag_service import TAG_NAME_REQUIRED
from app.services.tag_service import InvalidTagNameError
from app.services.tag_service import clean_tag_name
from app.services.tag_service import lookup_existing_tag
from app.services.tag_service import normalize_tag_name
from app.services.tag_service import on_tags_changed
from app.services.tag_service import stored_normalized_name
from app.services.tag_stored_names import rewrite_stored_tag_names

logger = logging.getLogger(__name__)

__all__ = [
    "TAG_NOT_FOUND",
    "TAG_TENANT_MISMATCH",
    "TagImpactEntry",
    "TagImpactReport",
    "TagMutationOutcome",
    "TagNotFoundError",
    "TagTenantMismatchError",
    "cleanup_unreferenced_tags",
    "delete_tags",
    "lock_tags",
    "merge_tags",
    "preview_tag_impact",
    "promote_tags_to_shared",
    "rename_tag",
    "rewrite_stored_tag_names",
    "touches_system_tag",
]

TAG_NOT_FOUND = "Tag not found"
TAG_TENANT_MISMATCH = "Tags from different tenants cannot be merged"

# Higher outranks lower; an unknown or missing origin counts as a person's.
_ORIGIN_RANK = {TAG_SOURCE_AUTO_AI: 0, TAG_SOURCE_AI_ACCEPTED: 1, TAG_SOURCE_MANUAL: 2}


class TagNotFoundError(OpenTranscribeError):
    """A requested tag no longer exists."""


class TagTenantMismatchError(OpenTranscribeError):
    """Tags of different tenants cannot be folded into one another."""


@dataclass(frozen=True)
class TagImpactEntry:
    """One tag's reach: files the caller can open, and files overall."""

    uuid: UUID
    name: str
    accessible_file_count: int
    total_file_count: int


@dataclass(frozen=True)
class TagImpactReport:
    """What an operation would touch; the totals count a file on several tags once."""

    tags: list[TagImpactEntry] = field(default_factory=list)
    accessible_file_count: int = 0
    total_file_count: int = 0


@dataclass
class TagMutationOutcome:
    """The result of an operation, shaped for ``TagMutationResult``."""

    impact: TagImpactReport
    tag: Tag | None = None
    merged: bool = False
    requires_confirmation: bool = False
    deleted_uuids: list[UUID] = field(default_factory=list)


# --- small rules ---------------------------------------------------------------------------


def _promote_origin(keep: str | None, other: str | None) -> str | None:
    """The origin a folded association should carry: whichever is more human.

    Ties keep ``keep``. An unrecorded (legacy) origin counts as manual and, when it wins,
    is recorded as manual.
    """
    rank_keep = _ORIGIN_RANK.get(keep or "", 2)
    rank_other = _ORIGIN_RANK.get(other or "", 2)
    if rank_other > rank_keep:
        return other or TAG_SOURCE_MANUAL
    return keep


def _better_confidence(first: float | None, second: float | None) -> float | None:
    """The larger confidence; a missing one loses to a number."""
    if first is None:
        return second
    if second is None:
        return first
    return max(first, second)


def touches_system_tag(tags: Iterable[Tag]) -> bool:
    """Whether any of the tags is part of the shared vocabulary."""
    return any(is_system_tag(tag) for tag in tags)


def lock_tags(db: Session, tag_ids: Iterable[int]) -> dict[int, Tag]:
    """Lock the tag rows in id order and return them by id; vanished ids are absent.

    Pending changes are flushed first and loaded instances are refreshed, so what comes back
    is what is stored, including the caller's own unflushed edits.
    """
    ids = sorted({int(i) for i in tag_ids})
    if not ids:
        return {}
    db.flush()
    rows = db.scalars(
        select(Tag)
        .where(Tag.id.in_(ids))
        .order_by(Tag.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return {tag.id: tag for tag in rows}


def _locked_or_raise(db: Session, tag_ids: list[int]) -> list[Tag]:
    """The tags for sorted ``tag_ids``, locked; raises when any has vanished."""
    locked = lock_tags(db, tag_ids)
    missing = [i for i in tag_ids if i not in locked]
    if missing:
        raise TagNotFoundError(TAG_NOT_FOUND)
    return [locked[i] for i in tag_ids]


def _files_of(db: Session, tag_ids: Iterable[int]) -> list[int]:
    """Distinct files carrying any of the tags, in association order."""
    ids = list(tag_ids)
    if not ids:
        return []
    rows = db.scalars(
        select(FileTag.media_file_id)
        .where(FileTag.tag_id.in_(ids), FileTag.media_file_id.is_not(None))
        .order_by(FileTag.id)
    )
    return list(dict.fromkeys(int(fid) for fid in rows if fid is not None))


def _strip_stored_names(db: Session, tags: list[Tag], replacement: str | None) -> None:
    """Rewrite watch-source names per tenant for tags that are about to disappear."""
    by_tenant: dict[tuple[str] | tuple[str, int], set[str]] = {}
    for tag in tags:
        by_tenant.setdefault(tenant_key(tag), set()).add(stored_normalized_name(tag))
    for key, forms in by_tenant.items():
        rewrite_stored_tag_names(db, forms, replacement, tenant=key)


# --- impact --------------------------------------------------------------------------------


def preview_tag_impact(
    db: Session,
    tag_ids: Iterable[int],
    *,
    user_id: int,
    organization_id: int | None = None,
    association_source: str | None = None,
) -> TagImpactReport:
    """How many files each tag, and all of them together, would touch.

    Args:
        db: Session.
        tag_ids: Tags to measure; the report follows this order (repeats included).
        user_id: The caller, whose accessible files are counted separately.
        organization_id: The request tenant (None = personal workspace).
        association_source: Count only associations with this origin.
    """
    ordered = [int(i) for i in tag_ids]
    if not ordered:
        return TagImpactReport()
    distinct_ids = sorted(set(ordered))
    openable = select(accessible_file_ids_subquery(db, user_id, organization_id))
    reachable = func.count(
        distinct(case((FileTag.media_file_id.in_(openable), FileTag.media_file_id)))
    )
    overall = func.count(distinct(FileTag.media_file_id))

    counted: list[ColumnElement[bool]] = [FileTag.media_file_id.is_not(None)]
    if association_source is not None:
        counted.append(FileTag.source == association_source)

    per_tag = db.execute(
        select(Tag.id, Tag.uuid, Tag.name, reachable, overall)
        .select_from(Tag)
        .outerjoin(FileTag, and_(FileTag.tag_id == Tag.id, *counted))
        .where(Tag.id.in_(distinct_ids))
        .group_by(Tag.id)
    ).all()
    totals = db.execute(
        select(reachable, overall).where(FileTag.tag_id.in_(distinct_ids), *counted)
    ).one()

    by_id = {row[0]: row for row in per_tag}
    entries = [
        TagImpactEntry(by_id[i][1], by_id[i][2], int(by_id[i][3]), int(by_id[i][4]))
        for i in ordered
        if i in by_id
    ]
    return TagImpactReport(entries, int(totals[0]), int(totals[1]))


# --- folding -------------------------------------------------------------------------------


def _move_associations(db: Session, survivor: Tag, doomed_ids: list[int]) -> list[int]:
    """Point the doomed tags' file associations at the survivor.

    A file that would carry the survivor twice keeps one association, with the more human
    origin and the higher confidence.

    Returns:
        The affected file ids, in association order.

    Raises:
        HoldRefusedError: A file is under a hold; nothing has been changed.
    """
    links = list(
        db.scalars(select(FileTag).where(FileTag.tag_id.in_(doomed_ids)).order_by(FileTag.id))
    )
    affected = list(
        dict.fromkeys(int(link.media_file_id) for link in links if link.media_file_id is not None)
    )
    assert_content_mutable(db, affected)

    keepers: dict[int, FileTag] = {}
    if affected:
        for own in db.scalars(
            select(FileTag).where(
                FileTag.tag_id == survivor.id, FileTag.media_file_id.in_(affected)
            )
        ):
            if own.media_file_id is not None:
                keepers[int(own.media_file_id)] = own
    _repoint(db, survivor, links, keepers)
    return affected


def _repoint(db: Session, survivor: Tag, links: list[FileTag], keepers: dict[int, FileTag]) -> None:
    """Merge duplicates into their keeper, delete them, then move the rest.

    The duplicates go first so the unique (file, tag) pair never holds two rows.
    """
    redundant: list[FileTag] = []
    moving: list[FileTag] = []
    for link in links:
        file_id = link.media_file_id
        keeper = keepers.get(int(file_id)) if file_id is not None else None
        if keeper is None:
            moving.append(link)
            if file_id is not None:
                keepers[int(file_id)] = link
            continue
        keeper.source = _promote_origin(keeper.source, link.source)
        keeper.ai_confidence = _better_confidence(keeper.ai_confidence, link.ai_confidence)
        redundant.append(link)
    for link in redundant:
        db.delete(link)
    db.flush()
    for link in moving:
        link.tag_id = survivor.id
    db.flush()


def _move_grants(db: Session, survivor: Tag, doomed_ids: list[int]) -> None:
    """Carry share grants over to the survivor, skipping grantees it already has."""
    if is_system_tag(survivor):
        return  # a system tag is visible to everyone; the doomed grants go with their tags
    held = {
        (grant.target_user_id, grant.target_group_id)
        for grant in db.scalars(select(TagShare).where(TagShare.tag_id == survivor.id))
    }
    for grant in db.scalars(
        select(TagShare).where(TagShare.tag_id.in_(doomed_ids)).order_by(TagShare.id)
    ):
        grantee = (grant.target_user_id, grant.target_group_id)
        if grantee in held:
            continue
        if grant.target_user_id is not None and grant.target_user_id == survivor.user_id:
            continue
        grant.tag_id = survivor.id
        held.add(grantee)
    db.flush()


def _fold(db: Session, survivor: Tag, doomed: list[Tag]) -> list[int]:
    """Move everything the doomed tags own onto the survivor, then delete them.

    Flushes, never commits.

    Returns:
        The files whose tags changed.
    """
    doomed_ids = [tag.id for tag in doomed]
    affected = _move_associations(db, survivor, doomed_ids)
    _move_grants(db, survivor, doomed_ids)
    if survivor.source == TAG_SOURCE_AUTO_AI:
        survivor.source = TAG_SOURCE_AI_ACCEPTED
    _strip_stored_names(db, doomed, survivor.name)
    for tag in doomed:
        db.delete(tag)
    db.flush()
    return affected


def merge_tags(
    db: Session,
    target_id: int,
    source_ids: Iterable[int],
    *,
    user_id: int,
    organization_id: int | None = None,
) -> TagMutationOutcome:
    """Fold the source tags into the target and commit.

    Raises:
        TagNotFoundError: The target or a source has vanished.
        TagTenantMismatchError: A source belongs to another tenant than a non-system target.
        HoldRefusedError: A file to move is under a hold.
    """
    sources = sorted({int(i) for i in source_ids} - {target_id})
    locked = lock_tags(db, [target_id, *sources])
    target = locked.get(target_id)
    doomed = [locked[i] for i in sources if i in locked]
    if target is None or len(doomed) != len(sources):
        raise TagNotFoundError(TAG_NOT_FOUND)
    if not is_system_tag(target) and any(tenant_key(t) != tenant_key(target) for t in doomed):
        raise TagTenantMismatchError(TAG_TENANT_MISMATCH)

    impact = preview_tag_impact(db, sources, user_id=user_id, organization_id=organization_id)
    if not doomed:
        return TagMutationOutcome(impact=impact, tag=target)

    system_scope = touches_system_tag([target, *doomed])
    deleted_uuids = [tag.uuid for tag in doomed]
    affected = _fold(db, target, doomed)
    db.commit()
    on_tags_changed(db, affected, user_id=user_id, system_scope=system_scope)
    return TagMutationOutcome(impact=impact, tag=target, merged=True, deleted_uuids=deleted_uuids)


def _collision(db: Session, tag: Tag, cleaned: str, normalized: str, user_id: int) -> Tag | None:
    """Another tag in the renamed tag's own tenant that already answers to the new name."""
    if is_system_tag(tag):
        return db.scalars(
            select(Tag)
            .where(system_tag(), Tag.normalized_name == normalized, Tag.id != tag.id)
            .order_by(Tag.id)
            .limit(1)
        ).first()
    owner = tag.user_id if tag.user_id is not None else user_id
    return lookup_existing_tag(db, normalized, cleaned, owner, tag.organization_id)


def rename_tag(
    db: Session,
    tag_id: int,
    new_name: str,
    *,
    confirm_merge: bool = False,
    user_id: int,
    organization_id: int | None = None,
) -> TagMutationOutcome:
    """Rename a tag, or fold it into the tag that already has the new name.

    When the name belongs to another tag nothing changes unless ``confirm_merge``; the
    outcome then has ``requires_confirmation`` set and names that tag.

    Raises:
        InvalidTagNameError: The new name is empty once cleaned.
        TagNotFoundError: The tag has vanished.
    """
    cleaned = clean_tag_name(new_name)
    normalized = normalize_tag_name(cleaned)
    if not normalized:
        raise InvalidTagNameError(TAG_NAME_REQUIRED)
    tag = lock_tags(db, [tag_id]).get(tag_id)
    if tag is None:
        raise TagNotFoundError(TAG_NOT_FOUND)

    existing = _collision(db, tag, cleaned, normalized, user_id)
    if existing is not None and existing.id != tag.id:
        if confirm_merge:
            return merge_tags(
                db, existing.id, [tag.id], user_id=user_id, organization_id=organization_id
            )
        impact = preview_tag_impact(db, [tag.id], user_id=user_id, organization_id=organization_id)
        return TagMutationOutcome(impact=impact, tag=existing, requires_confirmation=True)

    impact = preview_tag_impact(db, [tag.id], user_id=user_id, organization_id=organization_id)
    affected = _files_of(db, [tag.id])
    was_system = is_system_tag(tag)
    previous = stored_normalized_name(tag)
    tag.name = cleaned
    tag.normalized_name = normalized
    rewrite_stored_tag_names(db, {previous}, cleaned, tenant=tenant_key(tag))
    db.flush()
    db.commit()
    on_tags_changed(db, affected, user_id=user_id, system_scope=was_system)
    return TagMutationOutcome(impact=impact, tag=tag)


def delete_tags(
    db: Session,
    tag_ids: Iterable[int],
    *,
    user_id: int,
    organization_id: int | None = None,
) -> TagMutationOutcome:
    """Delete tags together with their file associations and share grants.

    Raises:
        TagNotFoundError: A tag has vanished.
        HoldRefusedError: A file losing a tag is under a hold.
    """
    ids = sorted({int(i) for i in tag_ids})
    if not ids:
        return TagMutationOutcome(impact=TagImpactReport())
    tags = _locked_or_raise(db, ids)
    impact = preview_tag_impact(db, ids, user_id=user_id, organization_id=organization_id)
    affected = _files_of(db, ids)
    assert_content_mutable(db, affected)
    deleted_uuids = [tag.uuid for tag in tags]
    system_scope = touches_system_tag(tags)
    _strip_stored_names(db, tags, None)
    db.execute(delete(FileTag).where(FileTag.tag_id.in_(ids)))
    for tag in tags:
        db.delete(tag)
    db.commit()
    on_tags_changed(db, affected, user_id=user_id, system_scope=system_scope)
    return TagMutationOutcome(impact=impact, deleted_uuids=deleted_uuids)


def cleanup_unreferenced_tags(
    db: Session,
    *,
    acting_user_id: int,
    organization_id: int | None = None,
    all_users: bool = False,
) -> int:
    """Delete tags no file carries, anywhere; system tags are always kept.

    Unreferenced is measured deployment-wide, not against the caller's accessible files: a
    tag on a file its owner can no longer see still counts as used. Watch-source names are
    left alone.

    Args:
        db: Session.
        acting_user_id: The caller.
        organization_id: The request tenant, which scopes the default sweep.
        all_users: Sweep every account's tags instead of the caller's own in this tenant.

    Returns:
        The number of tags deleted.
    """
    used = select(FileTag.id).where(FileTag.tag_id == Tag.id).exists()
    statement = delete(Tag).where(~used, ~system_tag())
    if not all_users:
        tenant = (
            Tag.organization_id == organization_id
            if organization_id is not None
            else Tag.organization_id.is_(None)
        )
        statement = statement.where(Tag.user_id == acting_user_id, tenant)
    result = cast(
        "CursorResult[Any]",
        db.execute(statement, execution_options={"synchronize_session": "fetch"}),
    )
    deleted = result.rowcount or 0
    if not deleted:
        return 0
    db.commit()
    logger.info("Deleted %d unused tags (all_users=%s)", deleted, all_users)
    on_tags_changed(db, user_id=acting_user_id, system_scope=all_users)
    return int(deleted)


# --- promotion -----------------------------------------------------------------------------


def _same_form_ids(
    db: Session,
    form: str,
    *,
    keep: int,
    origin: tuple[int | None, int | None] | None,
) -> list[int]:
    """Other tags with this normalized name, optionally only those of the origin tenant."""
    query = select(Tag.id).where(Tag.normalized_name == form, Tag.id != keep)
    if origin is not None:
        origin_org, origin_user = origin
        if origin_org is not None:
            query = query.where(Tag.organization_id == origin_org)
        else:
            query = query.where(Tag.organization_id.is_(None), Tag.user_id == origin_user)
    return list(db.scalars(query.order_by(Tag.id)))


def _lowest_system_tag(db: Session, form: str, *, exclude: int) -> Tag | None:
    return db.scalars(
        select(Tag)
        .where(system_tag(), Tag.normalized_name == form, Tag.id != exclude)
        .order_by(Tag.id)
        .limit(1)
    ).first()


def promote_tags_to_shared(
    db: Session,
    tag_ids: Iterable[int],
    *,
    user_id: int,
    organization_id: int | None = None,
    fold_across_tenants: bool = True,
) -> TagMutationOutcome:
    """Publish tags to the shared vocabulary, folding same-named tags into the published one.

    A tag whose name already exists in the shared vocabulary is folded into that one. Otherwise
    the tag itself loses its owner and organization and the same-named tags are folded into
    it, across every tenant or, when ``fold_across_tenants`` is False, only its own.
    One commit at the end; a failure earlier changes nothing.

    Raises:
        TagNotFoundError: A tag has vanished.
        HoldRefusedError: A file to move is under a hold.
    """
    ids = sorted({int(i) for i in tag_ids})
    if not ids:
        return TagMutationOutcome(impact=TagImpactReport())
    requested = _locked_or_raise(db, ids)
    pending = [tag for tag in requested if not is_system_tag(tag)]
    if not pending:
        impact = preview_tag_impact(db, ids, user_id=user_id, organization_id=organization_id)
        return TagMutationOutcome(impact=impact)

    impact = preview_tag_impact(
        db, [tag.id for tag in pending], user_id=user_id, organization_id=organization_id
    )
    survivors: dict[str, Tag] = {}
    folded: dict[int, UUID] = {}
    affected: list[int] = []
    for tag in pending:
        if tag.id in folded:
            continue
        form = stored_normalized_name(tag)
        survivor = survivors.get(form) or _lowest_system_tag(db, form, exclude=tag.id)
        if survivor is not None:
            doomed_ids = [tag.id]
        else:
            origin = (tag.organization_id, tag.user_id)
            affected.extend(_files_of(db, [tag.id]))
            tag.user_id = None
            tag.organization_id = None
            survivor = tag
            doomed_ids = _same_form_ids(
                db, form, keep=tag.id, origin=None if fold_across_tenants else origin
            )
        survivors[form] = survivor
        if not doomed_ids:
            continue
        group = lock_tags(db, [survivor.id, *doomed_ids])
        if survivor.id not in group:
            raise TagNotFoundError(TAG_NOT_FOUND)
        doomed = [group[i] for i in doomed_ids if i in group]
        folded.update({d.id: d.uuid for d in doomed})
        affected.extend(_fold(db, group[survivor.id], doomed))

    db.flush()
    db.commit()
    on_tags_changed(db, list(dict.fromkeys(affected)), user_id=user_id, system_scope=True)
    return TagMutationOutcome(impact=impact, deleted_uuids=[folded[i] for i in sorted(folded)])
