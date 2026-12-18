"""Reading the tag vocabulary for one caller: lists, usage, collisions and per-tag files.

:class:`TagCatalog` answers every read route of the tag plane with its wire model, ownership
and write right already filled in, so the handlers only validate and delegate. Usage always
counts the files the caller can open, never files they cannot see.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal
from uuid import UUID

from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.constants.tags import FUZZY_MATCH_THRESHOLD
from app.models.media import MediaFile
from app.models.tag import FileTag
from app.models.tag import Tag
from app.schemas.tag import Tag as TagSchema
from app.schemas.tag import TagCollisionCluster
from app.schemas.tag import TagFileList
from app.schemas.tag import TaggedFile
from app.schemas.tag import TagOnSelection
from app.schemas.tag import TagWithCount
from app.services.files.file_availability import exclude_unavailable
from app.services.files.formatting_service import FormattingService
from app.services.files.hidden_media_service import apply_hidden_mode
from app.services.system.redis_cache_service import TTL_TAGS
from app.services.system.redis_cache_service import redis_cache
from app.services.tags.tag_collisions import colliding_ids
from app.services.tags.tag_collisions import collision_clusters
from app.services.tags.tag_operations import TAG_NOT_FOUND
from app.services.tags.tag_operations import TagNotFoundError
from app.services.tags.tag_scope import TagWriteRights
from app.services.tags.tag_scope import owned_or_system
from app.services.tags.tag_scope import system_tag
from app.services.tags.tag_scope import visible_tag_id
from app.services.tags.tag_scope import visible_to

TagKind = Literal["all", "mine", "system", "shared_with_me"]


def tag_list_cache_key(user_id: int) -> str:
    """Redis key of a user's cached personal tag list (the unfiltered ``GET /tags``)."""
    return f"cache:tags:{user_id}"


class TagCatalog:
    """The vocabulary as one caller sees it."""

    def __init__(self, db: Session, rights: TagWriteRights) -> None:
        self.db = db
        self.rights = rights
        self.scope = rights.scope

    def usage(self) -> dict[int, int]:
        """Per tag id, how many distinct files the caller can open carry it (absent = none)."""
        rows = self.db.execute(
            select(FileTag.tag_id, func.count(func.distinct(FileTag.media_file_id)))
            .where(
                FileTag.tag_id.is_not(None),
                FileTag.media_file_id.in_(self.scope.openable_file_ids(self.db)),
            )
            .group_by(FileTag.tag_id)
        )
        return {int(tag_id): int(count) for tag_id, count in rows}

    def _cacheable(self, unused: bool, colliding: bool, kind: TagKind) -> bool:
        """Only the unfiltered personal list is cached, and never under a support grant."""
        unfiltered = not unused and not colliding and kind == "all"
        personal = self.scope.organization_id is None
        return settings.READ_CACHE_ENABLED and unfiltered and personal and not self.rights.refused

    def listing(
        self, *, unused: bool = False, colliding: bool = False, kind: TagKind = "all"
    ) -> list[TagWithCount]:
        """Every tag the caller can see, most used first, then by name.

        Args:
            unused: Only tags none of the caller's accessible files carry.
            colliding: Only tags whose name folds like another tag's.
            kind: Narrow to one ownership kind.

        Raises:
            ValueError: ``kind`` is not a known ownership kind.
        """
        if kind not in ("all", "mine", "system", "shared_with_me"):
            raise ValueError(f"unknown tag scope {kind!r}")
        cache_key = tag_list_cache_key(self.scope.user_id)
        cacheable = self._cacheable(unused, colliding, kind)
        if cacheable:
            cached = redis_cache.get(cache_key)
            if cached is not None:
                return [TagWithCount.model_validate(row) for row in cached]

        # Computing the collisions may commit a repair, which expires loaded rows: do it first.
        keep = colliding_ids(self.db, self.scope) if colliding else None
        query = select(Tag).where(
            visible_to(self.db, self.scope.user_id, self.scope.organization_id)
        )
        if kind == "mine":
            query = query.where(Tag.user_id == self.scope.user_id)
        elif kind == "system":
            query = query.where(system_tag())
        elif kind == "shared_with_me":
            query = query.where(~system_tag(), Tag.user_id.is_distinct_from(self.scope.user_id))

        counts = self.usage()
        rows = [
            TagWithCount(**self.rights.label(tag).model_dump(), usage_count=counts.get(tag.id, 0))
            for tag in self.db.scalars(query)
            if (keep is None or tag.id in keep) and not (unused and counts.get(tag.id, 0))
        ]
        rows.sort(key=lambda row: (-row.usage_count, row.name))
        if cacheable:
            redis_cache.set(cache_key, [row.model_dump(mode="json") for row in rows], ttl=TTL_TAGS)
        return rows

    def unused(self) -> list[TagSchema]:
        """The tenant's and the system's tags that no file the caller can open carries, by name."""
        on_open_file = (
            select(FileTag.id)
            .where(
                FileTag.tag_id == Tag.id,
                FileTag.media_file_id.in_(self.scope.openable_file_ids(self.db)),
            )
            .exists()
        )
        reach = owned_or_system(self.scope.user_id, self.scope.organization_id)
        query = select(Tag).where(reach, ~on_open_file).order_by(Tag.name)
        return [self.rights.label(tag) for tag in self.db.scalars(query)]

    def collisions(self, threshold: float = FUZZY_MATCH_THRESHOLD) -> list[TagCollisionCluster]:
        """Clusters of tags whose names fold alike, each with a suggested survivor."""
        return collision_clusters(self.db, self.rights, self.usage, threshold)

    def on_files(self, file_ids: Iterable[int]) -> list[TagOnSelection]:
        """The tags a selection carries, and on how many of its files the caller can open.

        Ordered by that count, then name.
        """
        selection = list(file_ids)
        if not selection:
            return []
        carrying = func.count(func.distinct(FileTag.media_file_id))
        rows = self.db.execute(
            select(Tag, carrying)
            .join(FileTag, FileTag.tag_id == Tag.id)
            .where(
                FileTag.media_file_id.in_(selection),
                FileTag.media_file_id.in_(self.scope.openable_file_ids(self.db)),
            )
            .group_by(Tag.id)
            .order_by(carrying.desc(), Tag.name)
        )
        return [
            TagOnSelection(
                **self.rights.label(tag).model_dump(),
                file_count=int(count),
                selection_size=len(selection),
            )
            for tag, count in rows
        ]

    def files_of(
        self, tag_uuid: UUID, *, limit: int, include_quarantined: bool, hidden: str
    ) -> TagFileList:
        """The caller's openable files carrying a visible tag, newest upload first, and the total.

        Raises:
            TagNotFoundError: The tag does not exist or the caller cannot see it.
        """
        tag_id = visible_tag_id(self.db, tag_uuid, self.scope.user_id, self.scope.organization_id)
        if tag_id is None:
            raise TagNotFoundError(TAG_NOT_FOUND)
        query = self.db.query(MediaFile).filter(
            MediaFile.id.in_(select(FileTag.media_file_id).where(FileTag.tag_id == tag_id)),
            MediaFile.id.in_(self.scope.openable_file_ids(self.db)),
        )
        query = exclude_unavailable(query, include_quarantined=include_quarantined)
        query = apply_hidden_mode(query, self.scope.user_id, hidden)
        total = query.count()
        newest = query.order_by(MediaFile.upload_time.desc().nulls_last(), MediaFile.id.desc())
        return TagFileList(total=total, files=[_tagged(row) for row in newest.limit(limit)])


def _tagged(media_file: MediaFile) -> TaggedFile:
    return TaggedFile(
        uuid=media_file.uuid,
        display_title=media_file.title or media_file.filename or str(media_file.uuid),
        status=getattr(media_file.status, "value", media_file.status),
        formatted_duration=FormattingService.format_duration(media_file.duration),
    )
