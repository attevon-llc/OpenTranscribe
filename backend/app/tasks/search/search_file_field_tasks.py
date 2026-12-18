"""Celery tasks that rewrite one field family of an already-indexed file.

``update_file_access_index`` (ACL fields), ``update_file_tags_index`` (tag names) and
``index_file_summary`` (the summary plane) each touch a slice of the search documents
without re-embedding the transcript; the transcript indexer itself lives in
:mod:`app.tasks.search.search_indexing_task`.
"""

import logging
from dataclasses import dataclass
from dataclasses import field
from typing import Any

from opensearchpy.exceptions import OpenSearchException
from sqlalchemy.exc import SQLAlchemyError

from app.core.celery import celery_app
from app.core.enums import PostProcessingTask
from app.core.queues import UtilityPriority
from app.core.task_policy import OneShotTask
from app.core.task_policy import TransientTask
from app.services.files.post_processing_status import tracks_post_processing
from app.services.search.chunk_index_topology import all_alias
from app.services.search.file_index_metadata import FileIndexMetadata

logger = logging.getLogger(__name__)


def _rewrite_file_documents(
    client: Any,
    file_id: int,
    *,
    assignments: str,
    params: dict[str, Any],
    what: str,
    refresh: bool = False,
) -> tuple[int, bool]:
    """Overwrite fields on every chunks-index document of one file.

    The query keys on ``file_id`` alone, with no plane filter: the fields written here (ACL,
    tags) are denormalised onto digest and summary documents too, and skipping those would
    leave a revoked share readable through a digest.

    One request per file keeps conflict counts attributable: ``conflicts="proceed"``
    skips a document another writer changed, and a single request over many files
    would report only a total, forcing a rebuild of all of them.

    Args:
        client: OpenSearch client.
        file_id: File whose documents are rewritten.
        assignments: Painless statements assigning ``ctx._source`` fields from ``params``.
        params: Script parameters.
        what: Label for the conflict-rebuild log line.
        refresh: Make the rewrite visible to search before returning.

    Returns:
        ``(documents updated, whether a rebuild was queued for skipped ones)``.
    """
    response = client.update_by_query(
        index=all_alias(),
        body={
            "query": {"term": {"file_id": file_id}},
            "script": {"source": assignments, "lang": "painless", "params": params},
        },
        conflicts="proceed",
        **({"refresh": True} if refresh else {}),
    )
    return int(response.get("updated", 0)), _rebuild_on_conflicts(response, file_id, what)


def _rebuild_on_conflicts(response: dict[str, Any], file_id: int, what: str) -> bool:
    """Queue the file's rebuild if the rewrite skipped documents; True when one was asked for.

    ``conflicts="proceed"`` skips a document another writer changed during the rewrite and
    only counts it, so without this the skipped documents kept the old value for good.
    """
    from app.services.search.reindex_dispatch import ReindexDispatch
    from app.services.search.reindex_dispatch import requeue_after_version_conflicts

    conflicts = int(response.get("version_conflicts", 0) or 0)
    outcome = requeue_after_version_conflicts(conflicts=conflicts, what=what, file_id=file_id)
    # ALREADY_PENDING counts: the pending rebuild reads Postgres when it runs.
    return outcome is not None and outcome is not ReindexDispatch.FAILED


#: File ids per page of a collection-wide ACL rewrite: one Postgres page, one pass.
ACCESS_REINDEX_PAGE = 200


@dataclass
class _AccessPass:
    """What one or more ACL-rewrite passes did, for the task result."""

    updated: int = 0
    files: int = 0
    errors: int = 0
    missing_file_ids: list[int] = field(default_factory=list)
    rebuild_queued: list[int] = field(default_factory=list)

    def merge(self, other: "_AccessPass") -> None:
        self.updated += other.updated
        self.files += other.files
        self.errors += other.errors
        self.missing_file_ids += other.missing_file_ids
        self.rebuild_queued += other.rebuild_queued

    def as_result(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "status": "success",
            "updated": self.updated,
            "files": self.files,
            "errors": self.errors,
        }
        if self.missing_file_ids:
            result["missing_file_ids"] = self.missing_file_ids
        if self.rebuild_queued:
            result["rebuild_queued"] = self.rebuild_queued
        return result


def _rewrite_access(client: Any, file_ids: list[int]) -> _AccessPass:
    """Rewrite ``accessible_user_ids`` and ``collection_ids`` on each file's documents.

    A file that fails is counted and logged, never raised, so one bad file does not stop the
    rest. ``get_users_with_file_access`` always seeds the set with the file's own owner, so an
    empty result means the ``MediaFile`` row itself could not be resolved: a real error,
    reported in ``missing_file_ids`` rather than skipped as a successful no-op.
    """
    from app.db.session_utils import session_scope
    from app.models.collection import CollectionMember
    from app.services.access.permission_service import PermissionService

    outcome = _AccessPass(files=len(file_ids))
    for file_id in file_ids:
        try:
            with session_scope() as db:
                accessible_ids = PermissionService.get_users_with_file_access(db, file_id)
                collection_ids = [
                    int(cid)
                    for (cid,) in db.query(CollectionMember.collection_id).filter(
                        CollectionMember.media_file_id == file_id
                    )
                ]

            if not accessible_ids:
                outcome.errors += 1
                outcome.missing_file_ids.append(file_id)
                logger.warning(
                    f"File {file_id} could not be resolved while computing access; "
                    "access index NOT updated for it"
                )
                continue

            file_updated, rebuilt = _rewrite_file_documents(
                client,
                int(file_id),
                assignments=(
                    "ctx._source.accessible_user_ids = params.ids; "
                    "ctx._source.collection_ids = params.cids"
                ),
                params={"ids": accessible_ids, "cids": collection_ids},
                what="Access index update",
                refresh=True,
            )
            outcome.updated += file_updated
            if rebuilt:
                outcome.rebuild_queued.append(int(file_id))
            logger.debug(
                f"Updated accessible_user_ids for file {file_id}: "
                f"{file_updated} chunks, {len(accessible_ids)} users"
            )

        except (OpenSearchException, SQLAlchemyError) as e:
            outcome.errors += 1
            logger.error(f"Failed to update access index for file {file_id}: {e}", exc_info=True)
    return outcome


@celery_app.task(
    name="update_file_access_index",
    base=OneShotTask,
    priority=UtilityPriority.ROUTINE,
)
def update_file_access_index(file_ids: list[int]) -> dict[str, Any]:
    """Reindex accessible_user_ids and collection_ids for specified MEDIA files.

    Called when:
    - Collection share is created/updated/revoked
    - Group membership changes
    - File is added to/removed from a collection

    Computes the full set of user IDs with access to each file and
    performs a bulk partial update on the OpenSearch index. ``collection_ids`` is
    refreshed in the same pass: it is the second arm of the read-access clause
    (``search/access_filter``, organization collections), so it must follow every
    add to or removal from a collection, not only the ones that change a share.

    Args:
        file_ids: List of media file integer IDs to update.

    Returns:
        Dict with update stats. ``missing_file_ids`` (only present when non-empty)
        lists ids for which no accessible-user set could be computed at all — a
        real anomaly (``PermissionService.get_users_with_file_access`` always
        includes the file's own owner unless the ``MediaFile`` row itself no
        longer exists), counted in ``errors`` rather than silently skipped, so a
        caller can tell "this file has no rights to propagate" apart from "we
        never touched this file's ACL."
    """
    from app.services.opensearch_service import get_opensearch_client

    if not file_ids:
        return {"status": "skipped", "reason": "no_file_ids"}

    client = get_opensearch_client()
    if not client:
        logger.warning("OpenSearch client not available, skipping access index update")
        return {"status": "skipped", "reason": "no_opensearch"}

    outcome = _rewrite_access(client, file_ids)

    # Unconditional — including when errors > 0. A chat retrieval cache entry is
    # keyed ACL-blind (see retrieval_cache.cache_key), so an ACL rewrite here is
    # invisible to it unless the corpus version moves. This must run AFTER the
    # update_by_query loop above (which passed refresh=True), so a forced cache
    # miss re-runs against the now-corrected index rather than racing it. A
    # bump is never incorrect — worst case is an extra cache miss — so it must
    # fire even on partial failure; fail safe, never fail closed on this.
    from app.services.chat.retrieval_cache import bump_corpus_version

    bump_corpus_version()

    logger.info(
        f"Access index update complete: {outcome.updated} chunks updated across "
        f"{outcome.files} files, {outcome.errors} errors"
    )
    return outcome.as_result()


@celery_app.task(
    name="update_file_access_index_for_collection",
    base=OneShotTask,
    priority=UtilityPriority.ROUTINE,
)
def update_file_access_index_for_collection(
    collection_id: int, collection_deleted: bool = False
) -> dict[str, Any]:
    """Reindex the ACL fields of every file in one collection, a page at a time.

    The request carries only the collection id: it no longer loads every member id and ships
    the list through the broker. The worker walks the members by keyset
    (``collection_member_file_id_page``) and rewrites each page with the same pass
    ``update_file_access_index`` runs.

    A deleted collection has no member rows left (``ON DELETE CASCADE``), so the walk reads
    the search index instead: every file whose documents still list the collection id is
    exactly the set whose ``accessible_user_ids`` and ``collection_ids`` are stale. A file
    added to the collection a moment earlier and not yet indexed under it is covered by the
    add's own ``update_file_access_index``, which re-reads Postgres when it runs.

    Args:
        collection_id: Integer id of the collection whose files are rewritten.
        collection_deleted: True when the collection row is already gone.

    Returns:
        The same stats as ``update_file_access_index``, or ``status: skipped`` when there is no
        OpenSearch client.
    """
    from app.db.session_utils import session_scope
    from app.services.media_collections.collection_queries import collection_member_file_id_page
    from app.services.opensearch_service import get_opensearch_client
    from app.services.search.collection_file_index import indexed_file_ids_page

    client = get_opensearch_client()
    if not client:
        logger.warning("OpenSearch client not available, skipping collection access update")
        return {"status": "skipped", "reason": "no_opensearch"}

    def page_of_members(after: int | None) -> list[int]:
        with session_scope() as db:
            return collection_member_file_id_page(
                db, collection_id, after_file_id=after, limit=ACCESS_REINDEX_PAGE
            )

    def page_of_indexed(after: int | None) -> list[int]:
        return indexed_file_ids_page(
            client, collection_id, after_file_id=after, size=ACCESS_REINDEX_PAGE
        )

    next_page = page_of_indexed if collection_deleted else page_of_members
    outcome = _AccessPass()
    after: int | None = None
    while True:
        try:
            page = next_page(after)
        except (OpenSearchException, SQLAlchemyError) as e:
            outcome.errors += 1
            logger.error(f"Could not page collection {collection_id} files: {e}", exc_info=True)
            break
        if not page:
            break
        outcome.merge(_rewrite_access(client, page))
        after = page[-1]
        if len(page) < ACCESS_REINDEX_PAGE:
            break

    # Bumped once, after every page, for the reason given in ``update_file_access_index``.
    from app.services.chat.retrieval_cache import bump_corpus_version

    bump_corpus_version()
    logger.info(
        f"Collection {collection_id} access update complete: {outcome.updated} chunks across "
        f"{outcome.files} files, {outcome.errors} errors"
    )
    return outcome.as_result()


@celery_app.task(
    bind=True,
    name="update_file_tags_index",
    base=TransientTask,
    priority=UtilityPriority.ROUTINE,
    max_retries=3,
    default_retry_delay=10,
)
def update_file_tags_index(self: Any, file_ids: list[int]) -> dict[str, Any]:
    """Rewrite the ``tags`` field on every search document of the given files.

    Chunk and digest documents alike are matched by ``file_id`` (no plane
    filter: a digest left with stale tags drops out of tag-scoped chat). The
    whole array is overwritten, so a re-run converges and a retry is safe.

    Args:
        file_ids: Integer ids of the media files whose tag set changed.

    Returns:
        Dict with ``status``; on success also ``updated`` (documents changed),
        ``files`` and ``errors`` (per-file OpenSearch failures).

    Raises:
        Exception: The tag lookup's own error, once the retry budget is spent
            (or immediately when called outside a worker).
    """
    from app.db.session_utils import session_scope
    from app.models.tag import FileTag
    from app.models.tag import Tag
    from app.services.opensearch_service import get_opensearch_client

    if not file_ids:
        return {"status": "skipped", "reason": "no_file_ids"}

    client = get_opensearch_client()
    if not client:
        logger.warning("OpenSearch is unavailable; skipping the tag index update")
        return {"status": "skipped", "reason": "no_opensearch"}

    names_by_file: dict[int, list[str]] = {}
    try:
        with session_scope() as db:
            rows = (
                db.query(FileTag.media_file_id, Tag.name)
                .join(Tag, Tag.id == FileTag.tag_id)
                .filter(FileTag.media_file_id.in_(file_ids))
                .all()
            )
            for media_file_id, name in rows:
                if media_file_id is not None:
                    names_by_file.setdefault(int(media_file_id), []).append(name)
    except Exception as exc:
        # Writing an empty array here would wipe every file's tags from search.
        logger.exception(f"Tag lookup failed for {len(file_ids)} files; retrying")
        raise self.retry(exc=exc) from exc

    index_name = all_alias()
    updated = 0
    errors = 0
    rebuild_queued: list[int] = []
    for file_id in file_ids:
        try:
            file_updated, rebuilt = _rewrite_file_documents(
                client,
                int(file_id),
                assignments="ctx._source.tags = params.tags",
                params={"tags": names_by_file.get(int(file_id), [])},
                what="Tag index update",
            )
            updated += file_updated
            if rebuilt:
                rebuild_queued.append(int(file_id))
        except OpenSearchException as e:
            errors += 1
            logger.error(
                f"Failed to update tags in the search index for file {file_id}: {e}", exc_info=True
            )

    if updated:
        try:
            client.indices.refresh(index=index_name)
        except OpenSearchException as e:
            logger.warning(f"Search index refresh after a tag update failed: {e}", exc_info=True)

    logger.info(
        f"Tag index update: {updated} documents across {len(file_ids)} files, {errors} errors"
    )
    result: dict[str, Any] = {
        "status": "success",
        "updated": updated,
        "files": len(file_ids),
        "errors": errors,
    }
    if rebuild_queued:
        result["rebuild_queued"] = rebuild_queued
    return result


@celery_app.task(
    name="index_file_summary",
    base=OneShotTask,
    priority=UtilityPriority.ROUTINE,
)
@tracks_post_processing(PostProcessingTask.SUMMARY_INDEXING, file_param="file_id")
def index_file_summary(file_id: int) -> dict[str, Any]:
    """Rebuild ONE file's summary plane from ``media_file.summary_data`` (issue #963).

    The *fresh-summary* trigger: ``index_transcript_chunks`` already regenerates
    the summary plane on every transcript rebuild (addendum G1), but a summary
    is generated — or cleared — LATER and independently of the transcript, so
    it needs its own light trigger. Dispatched AFTER the write that changed
    ``summary_data`` has COMMITTED — never from inside that transaction. A
    dispatch inside the transaction would either read uncommitted state or,
    worse, tempt a caller to pass the dict along instead of letting this task
    re-read it from Postgres, which is precisely the #67 shape
    (``_index_summary_plane`` has no ``summary_data`` parameter for exactly
    this reason).

    Args:
        file_id: Media file integer id. ``summary_data`` may be a populated
            dict, ``None`` (a cleared/never-generated summary — the plane
            prunes to zero), or anything else JSON-shaped; the document
            builder handles all three.

    Returns:
        Dict with ``status`` and ``summary_leaves`` (the count that landed).
    """
    from app.db.session_utils import session_scope
    from app.models.media import MediaFile
    from app.services.search.indexing_service import TranscriptIndexingService

    with session_scope() as db:
        media_file = db.query(MediaFile).filter(MediaFile.id == file_id).one_or_none()
        if media_file is None:
            logger.warning(f"index_file_summary: file {file_id} not found")
            return {"status": "not_found", "summary_leaves": 0}
        file_uuid = media_file.uuid
        user_id = media_file.user_id
        meta = FileIndexMetadata.from_media_file(db, media_file)

    indexing_service = TranscriptIndexingService()
    use_neural, provenance = indexing_service.embedding_mode(meta.organization_id)
    leaves = indexing_service._index_summary_plane(
        file_id=file_id,
        file_uuid=str(file_uuid),
        base_metadata=meta.plane_metadata(
            user_id=user_id, indexed_at=None, embedding_model=provenance
        ),
        use_neural=use_neural,
    )
    return {"status": "success", "summary_leaves": leaves}
