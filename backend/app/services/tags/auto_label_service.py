"""Auto-labeling service for AI-generated tags and collections.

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
from app.core.constants.tags import DEFAULT_AUTO_LABEL_CONFIDENCE_THRESHOLD
from app.core.constants.tags import TAG_SOURCE_AUTO_AI
from app.core.constants.tags import TAG_SOURCE_BULK_GROUP
from app.models.collection import Collection
from app.models.collection import CollectionMember
from app.models.media import MediaFile
from app.models.tag import Tag
from app.models.topic import TopicSuggestion
from app.services.audit import audit_outbox
from app.services.audit.content_audit import AuditedResource
from app.services.audit.content_audit import stage_content_event
from app.services.holds.hold_guard import frozen_states
from app.services.holds.hold_guard import is_frozen
from app.services.media_collections.collection_visibility import usable_collections
from app.services.tags.auto_label_queries import batch_files
from app.services.tags.auto_label_queries import collection_member
from app.services.tags.auto_label_queries import suggestions_for_files
from app.services.tags.auto_label_queries import tenant_collection_names
from app.services.tags.auto_label_queries import upload_batch
from app.services.tags.tag_files import attach
from app.services.tags.tag_scope import TagScope
from app.services.tags.tag_service import InvalidTagNameError
from app.services.tags.tag_service import TagChange
from app.services.tags.tag_service import TagName
from app.services.tags.tag_service import TagResolver
from app.services.tags.tag_service import names_are_similar
from app.services.tags.tag_service import normalize_tag_name
from app.services.takedown.takedown_processing_hold import is_under_takedown

logger = logging.getLogger(__name__)


class UnusableCollectionMatchError(ValueError):
    """A suggested collection name matches a collection the file owner cannot use."""


class AutoLabelService:
    """Service for auto-applying AI-generated tag and collection suggestions."""

    def __init__(self, db: Session):
        """Bind the service to ``db`` with empty per-scope match caches."""
        self.db = db
        # The fuzzy-match pool per scope: one tenant's suggestion must never be matched
        # against (and then attached from) another tenant's vocabulary (v420).
        self._tag_pools: dict[TagScope, list[Tag]] = {}
        # Collections belong to a tenant since v422: keyed the same way, so an
        # org recording can never fuzzy-match (and join) a personal collection or
        # another org's.
        self._collection_cache: dict[tuple[int, int | None], list[Collection]] = {}

    # =========================================================================
    # Matching suggestions to what exists
    # =========================================================================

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
        rows = tenant_collection_names(self.db, user_id, organization_id)
        return any(cid not in usable_ids and names_are_similar(name, cname) for cid, cname in rows)

    def _invalidate_collection_cache(
        self, user_id: int, organization_id: int | None = None
    ) -> None:
        """Invalidate a tenant's collection cache after creating a new collection."""
        self._collection_cache.pop((user_id, organization_id), None)

    def matching_tag(self, suggested_name: str, scope: TagScope) -> Tag | None:
        """The tag of ``scope`` a model's suggestion should reuse, or None.

        The folded name decides first; failing that, the closest similar name in the scope's
        own vocabulary (its tenant's tags and the system's, so no other tenant's row is ever
        reused). Reusing a merely similar tag without asking anyone is reserved for this
        service: the name came from a model, so there is no person to confirm it. Names a
        person typed resolve on the folded name only.

        Raises:
            InvalidTagNameError: The suggestion is empty once cleaned.
        """
        resolver = TagResolver(self.db, scope)
        exact = resolver.find(TagName.parse(suggested_name))
        if exact is not None:
            return exact
        if scope not in self._tag_pools:
            self._tag_pools[scope] = resolver.candidates()
        return resolver.closest(suggested_name, pool=self._tag_pools[scope])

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
            if names_are_similar(suggested_name, coll.name):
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
        # A held file's tags and collections are preserved as they were (legal-hold freeze), and
        # a file under takedown is not processed (D-046). The suggestion is not stamped, so the
        # labels can be applied once the hold or the takedown is released.
        if is_under_takedown(media_file) or is_frozen(self.db, int(media_file.id)):
            logger.info(f"Auto-label skipped for file {media_file.id}: held or under takedown")
            return result

        file_id = int(media_file.id)

        def apply_tag(name: str, confidence: float) -> int | None:
            tag = self._suggested_tag(media_file, name)
            # Not hold-checked again: the frozen gate above already decided, and a file held
            # while its first run is still in flight finishes that run.
            linked = attach(
                self.db,
                file_id,
                tag.id,
                source=TAG_SOURCE_AUTO_AI,
                confidence=confidence,
                enforce_hold=False,
            )
            return file_id if linked else None

        def apply_collection(name: str, confidence: float) -> Collection | None:
            # Like tags: the collection is the FILE's tenant's, credited to the file owner (#1051).
            collection, _created = self._get_or_create_collection_with_dedup(
                name, int(media_file.user_id), organization_id=media_file.organization_id
            )
            joined = self._add_file_to_collection(media_file, collection, confidence)
            return collection if joined else None

        # One announcement after the commit for every file that gained a tag, not one per tag:
        # each drops cached lists and queues a reindex.
        tagged = (
            self._apply_each(
                "tags", suggestion.suggested_tags or [], confidence_threshold, apply_tag, result
            )
            if apply_tags
            else []
        )
        joined_collections: list[Collection] = []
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

        if tagged:
            # Unattended: the file owner stands in for the acting user.
            TagChange(tagged, int(media_file.user_id)).announce(self.db)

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
            from app.tasks.search.search_file_field_tasks import update_file_access_index

            update_file_access_index.delay([int(media_file.id)])
        audit_outbox.deliver_staged(self.db)

    def _suggested_tag(self, media_file: MediaFile, name: str) -> Tag:
        """The tag a suggestion for ``media_file`` lands on, reused or created.

        The scope is the FILE's tenant credited to the file's owner (issue #1050): there is
        no current user on this background path, and an organization recording's tag belongs
        in that organization's vocabulary, never in the owner's personal one and never as a
        system row. A tag the file already carries under the name wins over creating one.
        """
        scope = TagScope(int(media_file.user_id), media_file.organization_id)
        reused = self.matching_tag(name, scope)
        if reused is not None:
            return reused
        created = TagResolver(self.db, scope).resolve(
            name, source=TAG_SOURCE_AUTO_AI, file_id=int(media_file.id)
        )
        self._tag_pools.pop(scope, None)
        return created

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

    def _add_file_to_collection(
        self, media_file: MediaFile, collection: Collection, confidence: float
    ) -> bool:
        """Add a file to a collection if not already a member; True when a row was written."""
        existing = collection_member(self.db, collection.id, media_file.id)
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
                normalized = normalize_tag_name(tag_data.get("name", ""))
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
        batch = upload_batch(self.db, batch_id)
        if not batch:
            return {"collections_created": 0, "files_grouped": 0}

        # Get all files in batch with their suggestions (batch-fetch, no N+1)
        files_in_batch = batch_files(self.db, batch_id)
        batch_file_ids = [mf.id for mf in files_in_batch]
        suggestions_batch = suggestions_for_files(self.db, batch_file_ids)
        suggestion_by_file = {s.media_file_id: s for s in suggestions_batch}

        # Collect (tenant, tag)->files mapping. Grouped per tenant (issue #1051):
        # a batch's files normally share one, but a collection must never hold
        # files of two tenants, so the grouping cannot assume it.
        # A held file joins no new collection (legal-hold freeze).
        # Nor does a file under takedown (D-046).
        frozen = frozen_states(self.db, batch_file_ids)
        tag_files = self._files_by_suggested_tag(
            [mf for mf in files_in_batch if int(mf.id) not in frozen and not is_under_takedown(mf)],
            suggestion_by_file,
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
