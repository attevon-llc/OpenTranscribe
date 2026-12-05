"""OpenSearch index structure and bulk-mode operations used by the reindex tasks."""

import logging
from contextlib import AbstractContextManager

from opensearchpy.exceptions import OpenSearchException

from app.core.config import settings
from app.services.embeddings.types import PROVIDER_OPENSEARCH
from app.services.opensearch_service.client import OpenSearchUnavailableError
from app.services.search.chunk_index_topology import cached_write_index

logger = logging.getLogger(__name__)

#: What an OpenSearch call can raise: a client/transport error, the shared client's
#: "unavailable" marker, or a socket-level failure. Anything else is a bug and propagates.
_OPENSEARCH_ERRORS = (OpenSearchException, OpenSearchUnavailableError, OSError)

#: How long one holder may own the chunks-index structure lock. Sized to the
#: guarded work (a delete + create + alias swap), NOT to a whole reindex — a TTL
#: long enough to cover hours of bulk indexing is also long enough to freeze
#: every other owner if the holder dies.
INDEX_STRUCTURE_LOCK_TIMEOUT_SECONDS = 60

#: How long a coordinator waits for that lock before proceeding without the
#: structural check. Bounded so a stuck holder delays a reindex rather than
#: failing it.
INDEX_STRUCTURE_LOCK_WAIT_SECONDS = 30


def _ensure_neural_pipeline_ready() -> bool:
    """Ensure neural search pipeline is ready for indexing.

    Returns:
        True if neural search is available and pipeline is ready.
    """
    if not settings.OPENSEARCH_NEURAL_SEARCH_ENABLED:
        return False

    try:
        from app.services.search.pipelines import ensure_neural_ingest_pipeline
        from app.services.search.pipelines import reset_neural_pipeline_state

        # Reset state to force re-check
        reset_neural_pipeline_state()

        if ensure_neural_ingest_pipeline():
            logger.info("Neural ingest pipeline ready for reindexing")
            return True
        else:
            logger.warning("Neural ingest pipeline not available")
            return False
    except _OPENSEARCH_ERRORS as e:
        logger.warning(f"Could not setup neural pipeline: {e}", exc_info=True)
        return False


def _refresh_index_and_clear_cache() -> None:
    """Refresh the search index after a reindex completes.

    Issue #666: this used to also call ``hybrid_search_service.clear_search_cache()``,
    a process-local dict clear that ran in whichever worker executed this
    coordinator — never the API process that actually served cached search
    responses, so it was a no-op where it mattered. That response cache has since
    been removed (concurrency audit L8), so there is nothing to clear.
    """
    try:
        from app.services.opensearch_service import opensearch_client

        if opensearch_client:
            opensearch_client.indices.refresh(index=settings.OPENSEARCH_CHUNKS_INDEX)
            logger.info("Refreshed search index after reindex completion")
    except _OPENSEARCH_ERRORS as e:
        logger.warning(f"Index refresh after reindex failed: {e}", exc_info=True)


def _set_bulk_indexing_mode() -> None:
    """Temporarily disable refresh_interval for faster bulk ingestion.

    During large reindex operations, the default 1-second refresh creates
    unnecessary Lucene segments.
    """
    try:
        from app.services.opensearch_service import opensearch_client

        if opensearch_client:
            opensearch_client.indices.put_settings(
                index=cached_write_index(),
                body={"index": {"refresh_interval": "-1"}},
            )
            logger.info("Set refresh_interval=-1 for bulk reindex")
    except _OPENSEARCH_ERRORS as e:
        logger.warning(f"Could not set bulk indexing mode: {e}", exc_info=True)


def _restore_normal_mode() -> None:
    """Restore normal refresh_interval after bulk ingestion."""
    try:
        from app.services.opensearch_service import opensearch_client

        if opensearch_client:
            opensearch_client.indices.put_settings(
                index=cached_write_index(),
                body={"index": {"refresh_interval": "1s"}},
            )
            logger.info("Restored refresh_interval=1s after reindex")
    except _OPENSEARCH_ERRORS as e:
        # Left at -1 the index never refreshes, so new documents stay unsearchable.
        logger.exception(f"Could not restore normal mode: {e}")


def _force_merge_after_reindex() -> None:
    """Force merge to consolidate Lucene segments after a full reindex.

    For HNSW kNN, each segment has its own graph — fewer segments means
    better recall. This is only called after a full reindex, not per-file.
    """
    try:
        from app.services.opensearch_service import opensearch_client

        if opensearch_client:
            opensearch_client.indices.forcemerge(
                index=cached_write_index(),
                max_num_segments=1,
                params={"wait_for_completion": "false"},
            )
            logger.info("Force merge initiated (running in background)")
    except _OPENSEARCH_ERRORS as e:
        logger.warning(f"Force merge after reindex failed (non-fatal): {e}", exc_info=True)


def index_structure_lock_key() -> str:
    """The Redis key of the chunk-plane structure lock (shared with the rebuild tasks)."""
    return f"opensearch_index_structure_lock:{settings.OPENSEARCH_CHUNKS_INDEX}"


def _index_structure_lock() -> "AbstractContextManager[bool]":
    """Mutual exclusion over structural changes to the shared chunks index.

    ``reindex_lock:{user_id}`` serialises coordinators **per owner**, which is
    correct for the data-copy phase and useless for the structure phase: the
    chunk plane is one shared object. The schema check below, the legacy
    migration and the rebuild's start, swap and rollback
    (``tasks/chunk_rebuild_task.py``) all hold this key, so two owners'
    coordinators cannot start two rebuilds.

    Blocking, but briefly. The guarded call is a no-op unless a rebuild is due, so waiting is cheap in the common case; a caller that gives
    up still indexes its own files (additive, always safe) and the next pass
    re-checks the structure.

    Returns:
        Context manager yielding True when the lock is held.
    """
    from app.utils.task_lock import task_lock_manager

    return task_lock_manager.acquire_lock(
        index_structure_lock_key(),
        timeout=INDEX_STRUCTURE_LOCK_TIMEOUT_SECONDS,
        blocking_timeout=INDEX_STRUCTURE_LOCK_WAIT_SECONDS,
    )


def _check_and_recreate_stale_index() -> None:
    """Start a rebuild when the live chunk index is older than ``_INDEX_VERSION``.

    It used to DELETE the index and recreate it with the new mapping, so search was empty
    or partial until every owner's files were re-embedded. A schema bump is now a rebuild
    into a new versioned index with the same model, then an atomic alias swap
    (``services/search/chunk_rebuild.py``); the live index keeps answering throughout.

    An index with no ``_meta`` version is still left alone: its provenance is unknown.
    """
    from app.services.search import chunk_index_topology as topology
    from app.services.search.chunk_rebuild_run import active_run_id
    from app.services.search.index_schema import _INDEX_VERSION

    try:
        live = topology.live_index()
        if live is None:
            return
        stored_version = topology.index_meta(live).get("version")
        if stored_version is None:
            logger.warning(
                f"Index '{live}' carries no _meta version; not rebuilding an index of "
                "unknown provenance."
            )
            return
        if int(stored_version) >= _INDEX_VERSION or active_run_id() is not None:
            return
        from app.services.search.settings_service import get_search_embedding_model
        from app.tasks.chunk_rebuild_task import start_chunk_rebuild_task

        model_name = get_search_embedding_model()
        ml_model_id: str | None = None
        if settings.SEARCH_EMBEDDING_PROVIDER == PROVIDER_OPENSEARCH:
            from app.services.search.ml_model_service import get_ml_model_service

            ml_model_id = get_ml_model_service().get_active_model_id()
        logger.warning(
            f"Index '{live}' is version {stored_version}, latest is {_INDEX_VERSION}: "
            "starting a rebuild into a new versioned index."
        )
        start_chunk_rebuild_task.delay(
            model_name=model_name, ml_model_id=ml_model_id, triggered_by=None
        )
    except _OPENSEARCH_ERRORS as e:
        logger.exception(f"Failed to check the chunk index version: {e}")
