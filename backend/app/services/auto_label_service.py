"""
Auto-labeling service for AI-generated tags and collections.

Provides fuzzy deduplication, automatic application of high-confidence
suggestions, batch grouping for multi-file uploads, and retroactive
application to existing files.
"""

import logging
from collections.abc import Callable
from collections.abc import Iterable
from datetime import UTC
from datetime import datetime
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth.audit_events import AuditEventType
from app.core.constants import DEFAULT_AUTO_LABEL_CONFIDENCE_THRESHOLD
from app.core.constants import FUZZY_MATCH_THRESHOLD
from app.core.constants import TAG_SOURCE_AUTO_AI
from app.core.constants import TAG_SOURCE_BULK_GROUP
from app.models.collection import Collection
from app.models.collection import CollectionMember
from app.models.media import MediaFile
from app.models.tag import FileTag
from app.models.tag import Tag
from app.models.topic import TopicSuggestion
from app.services import audit_outbox
from app.services.collection_visibility import usable_collections
from app.services.content_audit import AuditedResource
from app.services.content_audit import stage_content_event
from app.services.hold_guard import frozen_states
from app.services.hold_guard import is_frozen
from app.services.permission_service import PermissionService
from app.services.tag_scope import owned_or_system
from app.services.tag_scope import tenant_first
from app.services.tag_service import InvalidTagNameError
from app.services.tag_service import names_are_similar
from app.services.tag_service import normalize_tag_name
from app.services.tag_service import on_tags_changed
from app.services.tag_service import resolve_or_create_tag
from app.services.tag_service import suggest_similar_tag

logger = logging.getLogger(__name__)


class UnusableCollectionMatchError(ValueError):
    """A suggested collection name matches a collection the file owner cannot use."""


class AutoLabelService:
    """Service for auto-applying AI-generated tag and collection suggestions."""

    def __init__(self, db: Session):
        self.db = db
        # Tags belong to a tenant since v420, so the fuzzy-match cache is keyed
        # by (user id, organization id). A single flat list would match one
        # tenant's suggestion against another tenant's vocabulary.
        self._tag_cache: dict[tuple[int, int | None], list[Tag]] = {}
        # Collections belong to a tenant since v422: keyed the same way, so an
        # org recording can never fuzzy-match (and join) a personal collection or
        # another org's.
        self._collection_cache: dict[tuple[int, int | None], list[Collection]] = {}

    # =========================================================================
    # Name Normalization & Fuzzy Matching
    # =========================================================================

    @staticmethod
    def normalize_name(name: str) -> str:
        """Normalize a name for deduplication comparison.

        A pass-through to ``tag_service.normalize_tag_name``, which is the only
        place tag-name normalization is defined. It is kept as a method because
        callers use it for more than tag lookup: the batch grouping keys the
        collections it creates by the normalized name.
        """
        return normalize_tag_name(name)

    @staticmethod
    def are_names_similar(a: str, b: str, threshold: float = FUZZY_MATCH_THRESHOLD) -> bool:
        """Report whether two names are close enough under SequenceMatcher.

        The comparison itself is ``tag_service.names_are_similar``; this method
        just forwards to it.
        """
        return names_are_similar(a, b, threshold)

    def _get_all_tags_cached(self, user_id: int, organization_id: int | None) -> list[Tag]:
        """Return the tenant's reusable tags, cached per instance to avoid N queries."""
        key = (user_id, organization_id)
        if key not in self._tag_cache:
            self._tag_cache[key] = (
                self.db.query(Tag).filter(owned_or_system(user_id, organization_id)).all()
            )
        return self._tag_cache[key]

    def _invalidate_tag_cache(self, user_id: int, organization_id: int | None) -> None:
        """Invalidate a tenant's tag cache after creating a new tag."""
        self._tag_cache.pop((user_id, organization_id), None)

    def _get_user_collections_cached(
        self, user_id: int, organization_id: int | None = None
    ) -> list[Collection]:
        """Return the collections ``user_id`` may add files to in the tenant, cached per instance.

        ``organization_id`` set: the org's collections the user can edit (a restricted one
        they cannot see is absent). ``None``: ``user_id``'s personal collections.
        """
        key = (user_id, organization_id)
        if key not in self._collection_cache:
            self._collection_cache[key] = usable_collections(self.db, user_id, organization_id)
        return self._collection_cache[key]

    def _matches_unusable_collection(
        self, name: str, user_id: int, organization_id: int | None
    ) -> bool:
        """True when ``name`` is similar to a tenant collection ``user_id`` cannot use.

        An LLM suggestion that matches a collection the file owner cannot see must neither
        add the file to it nor create a near-twin: the suggestion is skipped, so the
        automatic path never reveals or touches a restricted collection.
        """
        usable_ids = {c.id for c in self._get_user_collections_cached(user_id, organization_id)}
        rows = (
            self.db.query(Collection.id, Collection.name)
            .filter(PermissionService.collection_tenant_pred(user_id, organization_id))
            .all()
        )
        return any(
            cid not in usable_ids and self.are_names_similar(name, cname) for cid, cname in rows
        )

    def _invalidate_collection_cache(
        self, user_id: int, organization_id: int | None = None
    ) -> None:
        """Invalidate a tenant's collection cache after creating a new collection."""
        self._collection_cache.pop((user_id, organization_id), None)

    def find_existing_similar_tag(
        self, suggested_name: str, user_id: int, organization_id: int | None = None
    ) -> Tag | None:
        """Find an existing tag of the tenant that matches the suggested name.

        Scoped to the tenant's tags (``organization_id``; ``None`` = the user's
        personal ones) plus the system vocabulary — matching against every tag
        in the deployment would both leak other tenants' names into this file
        and attach their row across the tenant boundary.

        1. Exact normalized_name match (uses index)
        2. Fallback: SequenceMatcher scan of cached tags

        Acting on step 2 without anyone confirming it is reserved for this
        service: the name came from the model, so there is no person to ask.
        Paths that receive a name a person typed stop at step 1 and match
        normalized-exact only.
        """
        normalized = self.normalize_name(suggested_name)

        # Fast path: exact normalized match. tenant_first() puts a tenant row
        # ahead of a same-named system row.
        tag: Tag | None = (
            self.db.query(Tag)
            .filter(Tag.normalized_name == normalized, owned_or_system(user_id, organization_id))
            .order_by(*tenant_first())
            .first()
        )
        if tag:
            return tag

        # Slow path: fuzzy scan over the tenant-scoped tag cache. The cache is
        # keyed by tenant, so one tenant's suggestion can never match — and
        # then reuse — another tenant's row.
        return suggest_similar_tag(
            self.db,
            suggested_name,
            user_id=user_id,
            organization_id=organization_id,
            candidates=self._get_all_tags_cached(user_id, organization_id),
        )

    def find_existing_similar_collection(
        self, user_id: int, suggested_name: str, organization_id: int | None = None
    ) -> Collection | None:
        """Find an existing collection of the tenant matching the suggested name.

        Scoped to one tenant (``organization_id``; ``None`` = ``user_id``'s
        personal collections): matching across tenants put one tenant's
        recording into another tenant's collection (issue #1051).
        """
        user_collections = self._get_user_collections_cached(user_id, organization_id)
        for coll in user_collections:
            if self.are_names_similar(suggested_name, coll.name):
                return coll
        return None

    # =========================================================================
    # Auto-Apply Logic
    # =========================================================================

    def auto_apply_suggestions(
        self,
        media_file: MediaFile,
        suggestion: TopicSuggestion,
        user_id: int,
        confidence_threshold: float = DEFAULT_AUTO_LABEL_CONFIDENCE_THRESHOLD,
        apply_tags: bool = True,
        apply_collections: bool = True,
    ) -> dict:
        """Auto-apply high-confidence suggestions as tags and collections.

        Returns dict with auto_applied_tags, auto_applied_collections, skipped_tags,
        skipped_collections, failed_tags, failed_collections. A skip is a suggestion the
        labeler declined (blank name, below the threshold, an unusable collection); a
        failure is one a database error stopped. A suggestion with any failure is not
        stamped ``auto_apply_completed_at``, so a retroactive run retries it.
        """
        result: dict[str, Any] = {
            "auto_applied_tags": [],
            "auto_applied_collections": [],
            "skipped_tags": [],
            "skipped_collections": [],
            "failed_tags": [],
            "failed_collections": [],
        }
        # A held file's tags and collections are preserved as they were (legal-hold freeze).
        # The suggestion is not stamped, so the labels can be applied once the hold is released.
        if is_frozen(self.db, int(media_file.id)):
            logger.info(f"Auto-label skipped for file {media_file.id}: under a legal hold")
            return result

        def apply_tag(name: str, confidence: float) -> int | None:
            # The tag lands in the FILE's tenant (issue #1050), credited to the file
            # owner: this runs unattended, so there is no "current user" to attribute it to.
            tag = self._get_or_create_tag_with_dedup(
                name,
                int(media_file.user_id),
                organization_id=media_file.organization_id,
                file_id=int(media_file.id),
            )
            return (
                int(media_file.id) if self._add_tag_to_file(media_file, tag, confidence) else None
            )

        def apply_collection(name: str, confidence: float) -> Collection | None:
            # Like tags: the collection is the FILE's tenant's, credited to the file owner (#1051).
            collection, _created = self._get_or_create_collection_with_dedup(
                name, int(media_file.user_id), organization_id=media_file.organization_id
            )
            joined = self._add_file_to_collection(media_file, collection, confidence)
            return collection if joined else None

        # Files whose tag set actually changed, flushed through ``on_tags_changed`` once
        # after the commit: the hook drops every user's cached tag list and enqueues a
        # search refresh, so calling it per applied tag re-did that work T times.
        retagged_file_ids: list[int] = []
        joined_collections: list[Collection] = []
        if apply_tags:
            retagged_file_ids = self._apply_each(
                "tags", suggestion.suggested_tags or [], confidence_threshold, apply_tag, result
            )
        if apply_collections:
            joined_collections = self._apply_each(
                "collections",
                suggestion.suggested_collections or [],
                confidence_threshold,
                apply_collection,
                result,
            )

        suggestion.auto_applied_tags = result["auto_applied_tags"]
        suggestion.auto_applied_collections = result["auto_applied_collections"]
        if not (result["failed_tags"] or result["failed_collections"]):
            suggestion.auto_apply_completed_at = datetime.now(UTC)

        self._stage_collection_join_events(media_file, joined_collections)
        try:
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

        self._announce_collection_joins(media_file, joined_collections)

        if retagged_file_ids:
            # No request user on this background path; the hook resolves the file owners on
            # its own, so the owner's id stands in for the acting user.
            on_tags_changed(self.db, retagged_file_ids, user_id=int(media_file.user_id))

        logger.info(
            f"Auto-applied {len(result['auto_applied_tags'])} tags and "
            f"{len(result['auto_applied_collections'])} collections for file {media_file.id}; "
            f"{len(result['failed_tags'])} tag and "
            f"{len(result['failed_collections'])} collection failures"
        )

        return result

    def _apply_each[T](
        self,
        kind: str,
        items: list[dict],
        threshold: float,
        apply_one: Callable[[str, float], T | None],
        result: dict[str, Any],
    ) -> list[T]:
        """Apply each suggestion of one ``kind`` in its own SAVEPOINT; return the non-None outcomes.

        The SAVEPOINT is what keeps one suggestion's database error from aborting the
        transaction under every suggestion after it (and the final commit).
        """
        outcomes: list[T] = []
        for item in items:
            name = item.get("name", "")
            if not name or not name.strip() or item.get("confidence", 0.0) < threshold:
                result[f"skipped_{kind}"].append(name)
                continue
            # Explicit commit/rollback, not ``with begin_nested()``: see db/savepoint.isolated.
            savepoint = self.db.begin_nested()
            try:
                outcome = apply_one(name, item.get("confidence", 0.0))
                savepoint.commit()
            except (InvalidTagNameError, UnusableCollectionMatchError):
                savepoint.rollback()
                result[f"skipped_{kind}"].append(name)
                continue
            except SQLAlchemyError:
                savepoint.rollback()
                logger.exception(
                    "Auto-apply of a suggested %s failed with a database error",
                    kind.removesuffix("s"),
                )
                result[f"failed_{kind}"].append(name)
                continue
            if outcome is not None:
                outcomes.append(outcome)
            result[f"auto_applied_{kind}"].append(name)
        return outcomes

    def _stage_collection_join_events(
        self,
        media_file: MediaFile,
        joined_collections: list[Collection],
        source: str = "auto_label",
    ) -> None:
        """Before the commit: stage one membership event per collection joined (issue #1329).

        Staged in the join's own transaction, so the membership and its record commit or roll
        back together. The event is unattended, so the actor is the file's owner and ``source``
        says so.
        """
        for collection in joined_collections:
            stage_content_event(
                self.db,
                None,
                event=AuditEventType.COLLECTION_MEMBERSHIP_CHANGE,
                actor=media_file.user,
                resource=AuditedResource.collection(collection),
                details={
                    "added": 1,
                    "removed": 0,
                    "file_uuids": [str(media_file.uuid)],
                    "source": source,
                },
            )

    def _stage_grouped_joins(self, joins: Iterable[tuple[MediaFile, list[Collection]]]) -> None:
        """:meth:`_stage_collection_join_events` for each file a batch grouping moved."""
        for grouped_file, grouped_collections in joins:
            self._stage_collection_join_events(
                grouped_file, grouped_collections, source=TAG_SOURCE_BULK_GROUP
            )

    def _announce_collection_joins(
        self, media_file: MediaFile, joined_collections: list[Collection]
    ) -> None:
        """After the commit: refresh the search index and deliver the staged audit events.

        An organization file that joined a collection needs its chunks' ``collection_ids``
        rewritten (the org-collection read route, ``search/access_filter``).
        """
        if not joined_collections:
            return
        if media_file.organization_id is not None:
            from app.tasks.search_file_field_tasks import update_file_access_index

            update_file_access_index.delay([int(media_file.id)])
        audit_outbox.deliver_staged(self.db)

    def _get_or_create_tag_with_dedup(
        self,
        name: str,
        user_id: int,
        *,
        organization_id: int | None,
        file_id: int | None = None,
        source: str = TAG_SOURCE_AUTO_AI,
    ) -> Tag:
        """Get or create a tag in ``organization_id``'s tenant, fuzzy-matching to dedupe.

        ``user_id`` is the file owner and ``organization_id`` the file's tenant
        on the background path, so an LLM-suggested tag derived from an org
        recording lands in that org's shared vocabulary — never in the owner's
        personal one, where it would follow them into every other tenant — and
        never becomes an ownerless (deployment-visible) row.

        A fuzzy hit is reused here with no confirmation step, which is allowed
        only because this is the auto-labeling path (see
        :meth:`find_existing_similar_tag`).
        Creation itself delegates to the shared resolver so normalization, the
        length clamp, and the SAVEPOINT-guarded insert stay identical across
        every path.
        """
        existing = self.find_existing_similar_tag(name, user_id, organization_id)
        if existing:
            return existing

        tag = resolve_or_create_tag(
            self.db,
            name,
            user_id=user_id,
            organization_id=organization_id,
            source=source,
            file_id=file_id,
        )
        self._invalidate_tag_cache(user_id, organization_id)
        return tag

    def _get_or_create_collection_with_dedup(
        self,
        name: str,
        user_id: int,
        source: str = TAG_SOURCE_AUTO_AI,
        *,
        organization_id: int | None,
    ) -> tuple[Collection, bool]:
        """Get or create a collection in ``organization_id``'s tenant, fuzzy-matching.

        ``organization_id`` is the file's tenant (``None`` = personal, owned by
        ``user_id``); in an org, ``user_id`` is recorded as the creator only.

        Returns:
            ``(collection, created)`` — ``created`` is True only when this call
            actually inserted a new row. A caller must not infer "created" from
            a side effect (e.g. cache invalidation): the IntegrityError branch
            below also invalidates the cache when a lost race hands back an
            EXISTING collection, and inferring from that miscounted a collision
            as a create (issue #589).
        """
        existing = self.find_existing_similar_collection(user_id, name, organization_id)
        if existing:
            return existing, False
        if self._matches_unusable_collection(name, user_id, organization_id):
            raise UnusableCollectionMatchError(name)

        try:
            nested = self.db.begin_nested()
            collection = Collection(
                name=name, user_id=user_id, organization_id=organization_id, source=source
            )
            self.db.add(collection)
            self.db.flush()
            self._invalidate_collection_cache(user_id, organization_id)
            return collection, True
        except IntegrityError:
            nested.rollback()
            self._invalidate_collection_cache(user_id, organization_id)
            existing_collection = next(
                (
                    c
                    for c in self._get_user_collections_cached(user_id, organization_id)
                    if c.name == name
                ),
                None,
            )
            if existing_collection:
                return existing_collection, False
            raise

    def _add_tag_to_file(self, media_file: MediaFile, tag: Tag, confidence: float) -> bool:
        """Attach ``tag`` to the file unless the link already exists.

        Returns:
            True only when this call wrote a new file-tag row. The caller collects
            the ids of files that got one and runs ``on_tags_changed`` once for the
            whole batch; running it per tag repeated a global cache invalidation and
            a reindex enqueue for the same file.
        """
        existing = (
            self.db.query(FileTag)
            .filter(FileTag.media_file_id == media_file.id, FileTag.tag_id == tag.id)
            .first()
        )
        if existing:
            return False

        try:
            nested = self.db.begin_nested()
            file_tag = FileTag(
                media_file_id=media_file.id,
                tag_id=tag.id,
                source=TAG_SOURCE_AUTO_AI,
                ai_confidence=confidence,
            )
            self.db.add(file_tag)
            self.db.flush()
            return True
        except IntegrityError:
            nested.rollback()
            logger.debug(f"Duplicate file_tag for file={media_file.id} tag={tag.id}, skipping")
            return False

    def _add_file_to_collection(
        self, media_file: MediaFile, collection: Collection, confidence: float
    ) -> bool:
        """Add a file to a collection if not already a member; True when a row was written."""
        existing = (
            self.db.query(CollectionMember)
            .filter(
                CollectionMember.collection_id == collection.id,
                CollectionMember.media_file_id == media_file.id,
            )
            .first()
        )
        if existing:
            return False

        try:
            nested = self.db.begin_nested()
            member = CollectionMember(
                collection_id=collection.id,
                media_file_id=media_file.id,
                source=TAG_SOURCE_AUTO_AI,
                ai_confidence=confidence,
            )
            self.db.add(member)
            self.db.flush()
            return True
        except IntegrityError:
            nested.rollback()
            logger.debug(
                f"Duplicate collection_member for file={media_file.id} "
                f"collection={collection.id}, skipping"
            )
            return False

    # =========================================================================
    # Batch Grouping
    # =========================================================================

    def _files_by_suggested_tag(
        self, files: list[MediaFile], suggestion_by_file: dict[Any, TopicSuggestion]
    ) -> dict[tuple[int | None, str], list[MediaFile]]:
        """``(tenant, normalized tag) -> files`` suggesting it, each file once per key."""
        tag_files: dict[tuple[int | None, str], list[MediaFile]] = {}
        for mf in files:
            suggestion = suggestion_by_file.get(mf.id)
            if not suggestion or not suggestion.suggested_tags:
                continue
            for tag_data in suggestion.suggested_tags:
                normalized = self.normalize_name(tag_data.get("name", ""))
                if not normalized:
                    continue
                key = (mf.organization_id, normalized)
                bucket = tag_files.setdefault(key, [])
                if mf not in bucket:
                    bucket.append(mf)
        return tag_files

    def group_batch_by_topics(self, batch_id: int, user_id: int) -> dict:
        """Create shared collections for files in a batch that share topics.

        After all files in a batch complete topic extraction:
        1. Collect all suggested tags from batch files
        2. Normalize and cluster by similarity
        3. For tags appearing in 2+ files, create a shared collection
        """
        from app.models.upload_batch import UploadBatch as UploadBatchModel

        batch = self.db.query(UploadBatchModel).filter(UploadBatchModel.id == batch_id).first()
        if not batch:
            return {"collections_created": 0, "files_grouped": 0}

        # Get all files in batch with their suggestions (batch-fetch, no N+1)
        batch_files = self.db.query(MediaFile).filter(MediaFile.upload_batch_id == batch_id).all()
        batch_file_ids = [mf.id for mf in batch_files]
        suggestions_batch = (
            self.db.query(TopicSuggestion)
            .filter(TopicSuggestion.media_file_id.in_(batch_file_ids))
            .all()
            if batch_file_ids
            else []
        )
        suggestion_by_file = {s.media_file_id: s for s in suggestions_batch}

        # Collect (tenant, tag)->files mapping. Grouped per tenant (issue #1051):
        # a batch's files normally share one, but a collection must never hold
        # files of two tenants, so the grouping cannot assume it.
        # A held file joins no new collection (legal-hold freeze).
        frozen = frozen_states(self.db, batch_file_ids)
        tag_files = self._files_by_suggested_tag(
            [mf for mf in batch_files if int(mf.id) not in frozen], suggestion_by_file
        )

        # Create collections for shared topics (2+ files)
        collections_created = 0
        files_grouped = set()
        joined_by_file: dict[int, tuple[MediaFile, list[Collection]]] = {}

        for (organization_id, tag_name), files in tag_files.items():
            if len(files) < 2:
                continue

            # Create collection name from tag
            collection_name = tag_name.title()

            # _get_or_create_collection_with_dedup already does fuzzy lookup
            # internally and reports whether it actually inserted a row —
            # trust that signal rather than inferring it from a side effect
            # (issue #589: a collision that hands back an EXISTING collection
            # also invalidates the cache, so that inference miscounted it).
            try:
                collection, created = self._get_or_create_collection_with_dedup(
                    collection_name,
                    user_id,
                    source=TAG_SOURCE_BULK_GROUP,
                    organization_id=organization_id,
                )
            except UnusableCollectionMatchError:
                continue

            for mf in files:
                if self._add_file_to_collection(mf, collection, confidence=0.0):
                    joined_by_file.setdefault(int(mf.id), (mf, []))[1].append(collection)
                files_grouped.add(mf.id)

            if created:
                collections_created += 1

        batch.grouping_status = "completed"
        self._stage_grouped_joins(joined_by_file.values())
        try:
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

        for grouped_file, grouped_collections in joined_by_file.values():
            self._announce_collection_joins(grouped_file, grouped_collections)

        return {
            "collections_created": collections_created,
            "files_grouped": len(files_grouped),
        }
