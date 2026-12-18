"""Reading the tag vocabulary for one caller: lists, usage, collisions and per-tag files.

:class:`TagCatalog` answers every read route of the tag plane with its wire model, ownership
and write right already filled in, so the handlers only validate and delegate. Usage always
counts the files the caller can open, never files they cannot see.
"""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.constants.tags import FUZZY_MATCH_THRESHOLD
from app.models.media import MediaFile
from app.schemas.tag import Tag as TagSchema
from app.schemas.tag import TagCollisionCluster
from app.schemas.tag import TagFileList
from app.schemas.tag import TaggedFile
from app.schemas.tag import TagOnSelection
from app.schemas.tag import TagWithCount
from app.services.files.formatting_service import FormattingService
from app.services.system.redis_cache_service import TTL_TAGS
from app.services.system.redis_cache_service import redis_cache
from app.services.tags.tag_catalog_queries import TagKind
from app.services.tags.tag_catalog_queries import newest_tagged_files
from app.services.tags.tag_catalog_queries import tags_on_files
from app.services.tags.tag_catalog_queries import unused_tags
from app.services.tags.tag_catalog_queries import usage_counts
from app.services.tags.tag_catalog_queries import visible_tags
from app.services.tags.tag_collisions import colliding_ids
from app.services.tags.tag_collisions import collision_clusters
from app.services.tags.tag_operations import TAG_NOT_FOUND
from app.services.tags.tag_operations import TagNotFoundError
from app.services.tags.tag_scope import TagWriteRights
from app.services.tags.tag_scope_queries import visible_tag_id


def tag_list_cache_key(user_id: int) -> str:
    """Redis key of a user's cached personal tag list (the unfiltered ``GET /tags``)."""
    return f"cache:tags:{user_id}"


class TagCatalog:
    """The vocabulary as one caller sees it."""

    def __init__(self, db: Session, rights: TagWriteRights) -> None:
        """Bind the catalog to ``db`` and the caller's write ``rights`` (which carry the scope)."""
        self.db = db
        self.rights = rights
        self.scope = rights.scope

    def usage(self) -> dict[int, int]:
        """Per tag id, how many distinct files the caller can open carry it (absent = none)."""
        return usage_counts(self.db, self.scope)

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
        visible = visible_tags(self.db, self.scope, kind)
        counts = self.usage()
        rows = [
            TagWithCount(**self.rights.label(tag).model_dump(), usage_count=counts.get(tag.id, 0))
            for tag in visible
            if (keep is None or tag.id in keep) and not (unused and counts.get(tag.id, 0))
        ]
        rows.sort(key=lambda row: (-row.usage_count, row.name))
        if cacheable:
            redis_cache.set(cache_key, [row.model_dump(mode="json") for row in rows], ttl=TTL_TAGS)
        return rows

    def unused(self) -> list[TagSchema]:
        """The tenant's and the system's tags that no file the caller can open carries, by name."""
        return [self.rights.label(tag) for tag in unused_tags(self.db, self.scope)]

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
        return [
            TagOnSelection(
                **self.rights.label(tag).model_dump(),
                file_count=int(count),
                selection_size=len(selection),
            )
            for tag, count in tags_on_files(self.db, self.scope, selection)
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
        total, newest = newest_tagged_files(
            self.db,
            self.scope,
            tag_id,
            limit=limit,
            include_quarantined=include_quarantined,
            hidden=hidden,
        )
        return TagFileList(total=total, files=[_tagged(row) for row in newest])


def _tagged(media_file: MediaFile) -> TaggedFile:
    return TaggedFile(
        uuid=media_file.uuid,
        display_title=media_file.title or media_file.filename or str(media_file.uuid),
        status=getattr(media_file.status, "value", media_file.status),
        formatted_duration=FormattingService.format_duration(media_file.duration),
    )
