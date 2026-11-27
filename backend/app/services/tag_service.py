"""Tag names, tag lookup and creation, and the hook every tag change ends with.

Names are compared in a normalized form (case, ``-``/``_`` and spacing folded away), so
"Q3-Review", "q3 review" and "Q3__review" are one tag. A new tag is only created when no
visible one normalizes the same way. Nothing here commits: the caller owns the transaction,
except the repair of a stale stored normalization, which only ever flushes.
"""

from __future__ import annotations

import difflib
import logging
import re
from collections.abc import Iterable
from uuid import UUID

from kombu.exceptions import KombuError
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.constants import FUZZY_MATCH_THRESHOLD
from app.core.constants import TAG_SOURCE_MANUAL
from app.core.exceptions import OpenTranscribeError
from app.db.savepoint import isolated
from app.models.media import MediaFile
from app.models.tag import FileTag
from app.models.tag import Tag
from app.services.tag_scope import owned_or_system
from app.services.tag_scope import tenant_bound_or_system
from app.services.tag_scope import tenant_first

logger = logging.getLogger(__name__)

MAX_TAG_NAME_LENGTH = 50

_SEPARATORS = re.compile(r"[-_]+")
_WHITESPACE = re.compile(r"\s+")


TAG_NAME_REQUIRED = "Tag name is required"


class InvalidTagNameError(OpenTranscribeError):
    """The name is empty once cleaned (or consists only of separators)."""


# --- names ---------------------------------------------------------------------------------


def normalize_tag_name(name: str) -> str:
    """The comparison form of a tag name.

    Lower-cased, each run of ``-``/``_`` and then each run of whitespace collapsed to one
    space, stripped. Must stay identical to ``frontend/src/lib/utils/tagName.ts``.
    """
    if not name:
        return ""
    spaced = _SEPARATORS.sub(" ", name.lower())
    return _WHITESPACE.sub(" ", spaced).strip()


def clean_tag_name(name: str) -> str:
    """The name as it is stored: trimmed and cut to :data:`MAX_TAG_NAME_LENGTH` characters."""
    if not name:
        return ""
    return name.strip()[:MAX_TAG_NAME_LENGTH].strip()


def stored_normalized_name(tag: Tag) -> str:
    """The tag's normalized name, derived from its name when the column is empty."""
    return tag.normalized_name or normalize_tag_name(tag.name)


def names_are_similar(left: str, right: str, threshold: float = FUZZY_MATCH_THRESHOLD) -> bool:
    """Whether two names are the same tag or close enough to be a typo of it."""
    first, second = normalize_tag_name(left), normalize_tag_name(right)
    if not first or not second:
        return False
    if first == second:
        return True
    return difflib.SequenceMatcher(None, first, second).ratio() >= threshold


# --- lookup --------------------------------------------------------------------------------


def tags_by_uuid(db: Session, tag_uuids: Iterable[UUID]) -> dict[UUID, Tag]:
    """The tags with these public ids, in one query; unknown ids are absent."""
    wanted = list(dict.fromkeys(tag_uuids))
    if not wanted:
        return {}
    return {tag.uuid: tag for tag in db.scalars(select(Tag).where(Tag.uuid.in_(wanted)))}


def lookup_existing_tag(
    db: Session, normalized: str, name: str, user_id: int, organization_id: int | None
) -> Tag | None:
    """The tag a name resolves onto in the request tenant, or None.

    Matches by normalized name first and by exact stored name second (a row written before
    normalization was stored); the exact match repairs its missing normalization. A tenant
    row wins over a same-named system row.
    """
    scope = owned_or_system(user_id, organization_id)
    order = (*tenant_first(), Tag.id)
    row = db.scalars(
        select(Tag).where(scope, Tag.normalized_name == normalized).order_by(*order).limit(1)
    ).first()
    if row is not None:
        return row
    row = db.scalars(select(Tag).where(scope, Tag.name == name).order_by(*order).limit(1)).first()
    if row is not None and not row.normalized_name:
        row.normalized_name = normalized
        db.flush()
    return row


def lookup_tag_on_file(
    db: Session, normalized: str, file_id: int, organization_id: int | None
) -> Tag | None:
    """The tag already on ``file_id`` that this name normalizes onto, if any.

    Only tags that may sit on a file of that tenant count, so another tenant's same-named
    tag is never reused.
    """
    return db.scalars(
        select(Tag)
        .join(FileTag, FileTag.tag_id == Tag.id)
        .where(
            FileTag.media_file_id == file_id,
            Tag.normalized_name == normalized,
            tenant_bound_or_system(organization_id),
        )
        .order_by(*tenant_first(), Tag.id)
        .limit(1)
    ).first()


def suggest_similar_tag(
    db: Session,
    name: str,
    *,
    user_id: int,
    organization_id: int | None,
    threshold: float = FUZZY_MATCH_THRESHOLD,
    candidates: list[Tag] | None = None,
) -> Tag | None:
    """The first visible tag whose name is close to ``name``.

    Args:
        db: Session.
        name: The name to match.
        user_id: The caller.
        organization_id: The request tenant.
        threshold: Minimum similarity ratio.
        candidates: A pool the caller already loaded, in preference order; the tenant's
            tags (tenant rows first) are loaded when omitted.
    """
    if not normalize_tag_name(name):
        return None
    pool = candidates
    if pool is None:
        pool = list(
            db.scalars(
                select(Tag)
                .where(owned_or_system(user_id, organization_id))
                .order_by(*tenant_first(), Tag.id)
            )
        )
    return next((tag for tag in pool if names_are_similar(name, tag.name, threshold)), None)


# --- creation ------------------------------------------------------------------------------


def insert_tag_or_reread(
    db: Session,
    cleaned: str,
    normalized: str,
    *,
    user_id: int,
    organization_id: int | None,
    source: str,
) -> tuple[Tag, bool]:
    """Insert a tag; when another request won the race, return the winner instead.

    The insert runs in a savepoint, so losing on a unique index leaves the caller's
    transaction usable.

    Returns:
        ``(tag, created)``: ``created`` is False when an existing row was returned.

    Raises:
        IntegrityError: The insert failed and no row could be found to return.
    """

    def insert() -> Tag:
        tag = Tag(
            name=cleaned,
            user_id=user_id,
            organization_id=organization_id,
            source=source,
            normalized_name=normalized,
        )
        db.add(tag)
        db.flush()
        return tag

    try:
        tag = isolated(db, insert)
    except IntegrityError:
        winner = lookup_existing_tag(db, normalized, cleaned, user_id, organization_id)
        if winner is None:
            raise
        return winner, False
    return tag, True


def resolve_or_create_tag(
    db: Session,
    name: str,
    *,
    user_id: int,
    organization_id: int | None,
    source: str = TAG_SOURCE_MANUAL,
    file_id: int | None = None,
) -> Tag:
    """The tag a name stands for in the request tenant, created when none exists.

    Args:
        db: Session; nothing is committed.
        name: The name as typed.
        user_id: The owner of a tag that gets created. A created tag is never a system tag.
        organization_id: The request tenant.
        source: Origin recorded on a created tag.
        file_id: When given, a tag the file already carries under this name is reused.

    Raises:
        InvalidTagNameError: The name is empty once cleaned.
    """
    cleaned = clean_tag_name(name)
    normalized = normalize_tag_name(cleaned)
    if not normalized:
        raise InvalidTagNameError(TAG_NAME_REQUIRED)
    if file_id is not None:
        carried = lookup_tag_on_file(db, normalized, file_id, organization_id)
        if carried is not None:
            return carried
    existing = lookup_existing_tag(db, normalized, cleaned, user_id, organization_id)
    if existing is not None:
        return existing
    tag, _ = insert_tag_or_reread(
        db, cleaned, normalized, user_id=user_id, organization_id=organization_id, source=source
    )
    return tag


def resolve_or_create_tags(
    db: Session,
    names: Iterable[str],
    *,
    user_id: int,
    organization_id: int | None,
    source: str = TAG_SOURCE_MANUAL,
) -> list[Tag]:
    """Resolve many names with a constant number of lookups (two, plus one insert per new tag).

    Names that normalize alike share one tag (the first spelling is the one created) and
    empty names are skipped. A tag that cannot be created, because a concurrent request
    produced a conflicting row that is not visible here, is skipped with a warning.

    Returns:
        The tags in the order their normalized names first appeared. Nothing is committed.
    """
    spellings: dict[str, str] = {}
    for raw in names:
        cleaned = clean_tag_name(raw or "")
        form = normalize_tag_name(cleaned)
        if form:
            spellings.setdefault(form, cleaned)
    if not spellings:
        return []

    scope = owned_or_system(user_id, organization_id)
    order = (*tenant_first(), Tag.id)
    found: dict[str, Tag] = {}
    for row in db.scalars(
        select(Tag).where(scope, Tag.normalized_name.in_(list(spellings))).order_by(*order)
    ):
        if row.normalized_name is not None:
            found.setdefault(row.normalized_name, row)

    missing = [form for form in spellings if form not in found]
    if missing:
        by_name = select(Tag).where(scope, Tag.name.in_([spellings[form] for form in missing]))
        for row in db.scalars(by_name.order_by(*order)):
            form = normalize_tag_name(row.name)
            if form in missing and form not in found:
                found[form] = row
                if not row.normalized_name:
                    row.normalized_name = form

    resolved: list[Tag] = []
    for form, cleaned in spellings.items():
        tag = found.get(form)
        if tag is None:
            try:
                tag, _ = insert_tag_or_reread(
                    db,
                    cleaned,
                    form,
                    user_id=user_id,
                    organization_id=organization_id,
                    source=source,
                )
            except IntegrityError:
                logger.warning("Skipping tag %r: it could not be created or found", cleaned)
                continue
        resolved.append(tag)
    return resolved


# --- change hook ---------------------------------------------------------------------------


def on_tags_changed(
    db: Session,
    file_ids: Iterable[int] | None = None,
    *,
    user_id: int | None = None,
    system_scope: bool = False,
) -> list[int]:
    """Tell the rest of the system a tag change was committed.

    Drops the cached tag list and file pages of everyone concerned and queues a search
    reindex of the tags on the affected files. Both are best effort: the change is already
    committed, so an unreachable cache or broker is logged and does not fail the request.

    Args:
        db: Session (read only here).
        file_ids: Files whose tags changed; None entries are ignored.
        user_id: A user to invalidate even when they own none of the files.
        system_scope: The shared vocabulary changed, so every user's tag list is stale.

    Returns:
        The affected file ids, de-duplicated, in first-seen order.
    """
    affected = list(dict.fromkeys(int(fid) for fid in (file_ids or ()) if fid is not None))

    try:
        from app.services.redis_cache_service import redis_cache

        if system_scope:
            redis_cache.invalidate_tags_global()
        users: set[int] = set()
        if affected:
            users.update(
                db.scalars(
                    select(MediaFile.user_id)
                    .where(MediaFile.id.in_(affected), MediaFile.user_id.is_not(None))
                    .distinct()
                )
            )
        if user_id is not None:
            users.add(user_id)
        for uid in sorted(users):
            redis_cache.invalidate_tags(uid)
            redis_cache.invalidate_user_files(uid)
    except (RedisError, OSError, SQLAlchemyError):
        logger.debug("Tag cache invalidation failed", exc_info=True)

    if affected:
        from app.tasks import search_file_field_tasks

        try:
            search_file_field_tasks.update_file_tags_index.delay(affected)
        except (KombuError, OSError):
            logger.warning(
                "Could not queue the tag reindex for %d files", len(affected), exc_info=True
            )
    return affected
