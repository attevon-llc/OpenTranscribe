"""Tag names, finding or creating the tag a name stands for, and announcing a tag change.

Names compare in a folded form (case, ``-``/``_`` and spacing ignored), so "Q3-Review",
"q3 review" and "Q3__review" are one tag; a tag is only created when no tag in reach folds
the same way. :class:`TagResolver` does the finding and creating for one :class:`TagScope`
and never commits (the caller owns the transaction); :class:`TagChange` is what every
committed change hands to the caches and the search index.
"""

from __future__ import annotations

import difflib
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from uuid import UUID

from kombu.exceptions import KombuError
from redis.exceptions import RedisError
from sqlalchemy import Select
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.constants.tags import FUZZY_MATCH_THRESHOLD
from app.core.constants.tags import TAG_SOURCE_MANUAL
from app.core.exceptions import OpenTranscribeError
from app.db.savepoint import isolated
from app.models.media import MediaFile
from app.models.tag import FileTag
from app.models.tag import Tag
from app.services.tags.tag_scope import TagScope
from app.services.tags.tag_scope import owned_or_system
from app.services.tags.tag_scope import tenant_bound_or_system
from app.services.tags.tag_scope import tenant_first

logger = logging.getLogger(__name__)

MAX_TAG_NAME_LENGTH = 50

TAG_NAME_REQUIRED = "Tag name is required"

_SEPARATOR_RUN = re.compile(r"[-_]+")
_SPACE_RUN = re.compile(r"\s+")


class InvalidTagNameError(OpenTranscribeError):
    """The name is empty once cleaned (or consists only of separators)."""


# --- names ---------------------------------------------------------------------------------


def normalize_tag_name(name: str | None) -> str:
    """The folded form two names are compared in.

    Lower case; every run of ``-``/``_``, then every run of whitespace, becomes one space;
    ends trimmed. Must stay identical to ``frontend/src/lib/utils/tagName.ts``.
    """
    spaced = _SEPARATOR_RUN.sub(" ", (name or "").lower())
    return _SPACE_RUN.sub(" ", spaced).strip()


def clean_tag_name(name: str | None) -> str:
    """The name as stored: trimmed, at most :data:`MAX_TAG_NAME_LENGTH` characters."""
    return (name or "").strip()[:MAX_TAG_NAME_LENGTH].strip()


def stored_normalized_name(tag: Tag) -> str:
    """The tag's folded name, derived from its name while the column is still empty."""
    return tag.normalized_name or normalize_tag_name(tag.name)


def names_are_similar(left: str, right: str, threshold: float = FUZZY_MATCH_THRESHOLD) -> bool:
    """Whether two names fold to the same form or are close enough to be a typo of each other."""
    pair = normalize_tag_name(left), normalize_tag_name(right)
    if "" in pair:
        return False
    return pair[0] == pair[1] or difflib.SequenceMatcher(None, *pair).ratio() >= threshold


@dataclass(frozen=True)
class TagName:
    """A name as typed, in its stored and its folded form."""

    text: str
    form: str

    @classmethod
    def parse(cls, raw: str | None) -> TagName:
        """Clean and fold ``raw``.

        Raises:
            InvalidTagNameError: Nothing is left once the name is cleaned.
        """
        text = clean_tag_name(raw)
        form = normalize_tag_name(text)
        if not form:
            raise InvalidTagNameError(TAG_NAME_REQUIRED)
        return cls(text, form)


def tags_by_uuid(db: Session, tag_uuids: Iterable[UUID]) -> dict[UUID, Tag]:
    """The tags with these public ids, in one query; unknown ids are absent."""
    wanted = list(dict.fromkeys(tag_uuids))
    if not wanted:
        return {}
    return {tag.uuid: tag for tag in db.scalars(select(Tag).where(Tag.uuid.in_(wanted)))}


# --- finding and creating ------------------------------------------------------------------


class TagResolver:
    """Finds, and when asked creates, the tag a name stands for within one scope.

    A name resolves onto the scope tenant's own tags or the system vocabulary, a tenant row
    ahead of a same-named system row. A created tag belongs to the scope (owner and
    tenant) and is never a system tag. Nothing here commits.
    """

    def __init__(self, db: Session, scope: TagScope) -> None:
        self.db = db
        self.scope = scope

    def _reachable(self) -> Select[tuple[Tag]]:
        reach = owned_or_system(self.scope.user_id, self.scope.organization_id)
        return select(Tag).where(reach).order_by(*tenant_first(), Tag.id)

    def find(self, name: TagName) -> Tag | None:
        """The tag ``name`` resolves onto, or None.

        The folded form is tried first, then the exact stored name (a row written before
        the folded form was stored); such a row gets its folded form filled in.
        """
        by_form = self.db.scalars(self._reachable().where(Tag.normalized_name == name.form))
        hit = by_form.first()
        if hit is not None:
            return hit
        hit = self.db.scalars(self._reachable().where(Tag.name == name.text)).first()
        if hit is not None and not hit.normalized_name:
            hit.normalized_name = name.form
            self.db.flush()
        return hit

    def carried_by(self, file_id: int, name: TagName) -> Tag | None:
        """A tag already on the file that ``name`` folds onto.

        Only tags allowed on a file of the scope tenant count, whoever created them, so a
        second person tagging a shared file reuses the row instead of forking a twin.
        """
        query = (
            select(Tag)
            .join(FileTag, FileTag.tag_id == Tag.id)
            .where(
                FileTag.media_file_id == file_id,
                Tag.normalized_name == name.form,
                tenant_bound_or_system(self.scope.organization_id),
            )
            .order_by(*tenant_first(), Tag.id)
        )
        return self.db.scalars(query).first()

    def candidates(self) -> list[Tag]:
        """Every tag a name can resolve onto here, tenant rows ahead of system rows."""
        return list(self.db.scalars(self._reachable()))

    def closest(
        self,
        raw: str,
        *,
        pool: list[Tag] | None = None,
        threshold: float = FUZZY_MATCH_THRESHOLD,
    ) -> Tag | None:
        """The first tag whose name is similar to ``raw``.

        Args:
            raw: The name as given.
            pool: Candidates in preference order; every reachable tag when omitted.
            threshold: Minimum similarity ratio.
        """
        if not normalize_tag_name(raw):
            return None
        candidates = pool if pool is not None else self.candidates()
        return next(
            (tag for tag in candidates if names_are_similar(raw, tag.name, threshold)), None
        )

    def create(self, name: TagName, *, source: str) -> tuple[Tag, bool]:
        """Insert the tag, or hand back the row a concurrent request inserted first.

        The insert runs in a savepoint, so losing the race on a unique index leaves the
        caller's transaction usable.

        Returns:
            The tag, and whether this call inserted it.

        Raises:
            IntegrityError: The insert failed and no row answers to the name.
        """
        row = Tag(
            name=name.text,
            normalized_name=name.form,
            user_id=self.scope.user_id,
            organization_id=self.scope.organization_id,
            source=source,
        )

        def insert() -> Tag:
            self.db.add(row)
            self.db.flush()
            return row

        try:
            return isolated(self.db, insert), True
        except IntegrityError:
            winner = self.find(name)
            if winner is None:
                raise
            return winner, False

    def resolve(
        self, raw: str | None, *, source: str = TAG_SOURCE_MANUAL, file_id: int | None = None
    ) -> Tag:
        """The tag ``raw`` stands for, created when nothing answers to it.

        Args:
            raw: The name as typed.
            source: Origin recorded on a created tag.
            file_id: When given, a tag that file already carries under this name wins.

        Raises:
            InvalidTagNameError: The name is empty once cleaned.
        """
        name = TagName.parse(raw)
        if file_id is not None:
            on_file = self.carried_by(file_id, name)
            if on_file is not None:
                return on_file
        return self.find(name) or self.create(name, source=source)[0]

    def resolve_all(
        self, raws: Iterable[str | None], *, source: str = TAG_SOURCE_MANUAL
    ) -> list[Tag]:
        """Resolve many names with two lookups plus one insert per new tag.

        Names that fold alike share one tag (the first spelling is the one created); empty
        names are dropped. A name whose insert loses to a row this scope cannot reach is
        skipped with a warning.

        Returns:
            The tags in the order their folded forms first appear.
        """
        wanted: dict[str, TagName] = {}
        for raw in raws:
            text = clean_tag_name(raw)
            form = normalize_tag_name(text)
            if form and form not in wanted:
                wanted[form] = TagName(text, form)
        if not wanted:
            return []

        known: dict[str, Tag] = {}
        for row in self.db.scalars(self._reachable().where(Tag.normalized_name.in_(list(wanted)))):
            known.setdefault(row.normalized_name or "", row)
        unmatched = {name.text: form for form, name in wanted.items() if form not in known}
        if unmatched:
            for row in self.db.scalars(self._reachable().where(Tag.name.in_(list(unmatched)))):
                matched = unmatched.get(row.name)
                if matched is not None and matched not in known:
                    known[matched] = row
                    row.normalized_name = row.normalized_name or matched

        tags: list[Tag] = []
        for form, name in wanted.items():
            if form in known:
                tags.append(known[form])
                continue
            try:
                tags.append(self.create(name, source=source)[0])
            except IntegrityError:
                logger.warning("Skipping tag %r: it could not be created or found", name.text)
        return tags


# --- announcing a change -------------------------------------------------------------------


@dataclass(frozen=True)
class TagChange:
    """A committed tag change, as the caches and the search index need to hear of it.

    Attributes:
        file_ids: Files whose tags changed; None entries are ignored.
        actor_id: A user whose cached tag list is stale even if they own none of the files.
        vocabulary_wide: The shared vocabulary changed, so every user's tag list is stale.
    """

    file_ids: Iterable[int | None] = ()
    actor_id: int | None = None
    vocabulary_wide: bool = False

    def affected_files(self) -> list[int]:
        """The changed files, without repeats, in first-seen order."""
        return list(dict.fromkeys(int(fid) for fid in self.file_ids if fid is not None))

    def announce(self, db: Session) -> list[int]:
        """Drop the stale caches and queue a reindex of the changed files' tags.

        Both steps are best effort: the change is already committed, so a cache or broker
        that cannot be reached is logged and the request still succeeds.

        Returns:
            :meth:`affected_files`.
        """
        files = self.affected_files()
        self._drop_cached_lists(db, files)
        if files:
            self._queue_reindex(files)
        return files

    def _drop_cached_lists(self, db: Session, files: list[int]) -> None:
        try:
            from app.services.system.redis_cache_service import redis_cache

            if self.vocabulary_wide:
                redis_cache.invalidate_tags_global()
            stale = {self.actor_id} if self.actor_id is not None else set()
            if files:
                owners = select(MediaFile.user_id).where(
                    MediaFile.id.in_(files), MediaFile.user_id.is_not(None)
                )
                stale.update(db.scalars(owners.distinct()))
            for owner in sorted(stale):
                redis_cache.invalidate_tags(owner)
                redis_cache.invalidate_user_files(owner)
        except (RedisError, OSError, SQLAlchemyError):
            logger.debug("Tag cache invalidation failed", exc_info=True)

    @staticmethod
    def _queue_reindex(files: list[int]) -> None:
        from app.tasks.search import search_file_field_tasks

        try:
            search_file_field_tasks.update_file_tags_index.delay(files)
        except (KombuError, OSError):
            logger.warning(
                "Could not queue the tag reindex for %d files", len(files), exc_info=True
            )
