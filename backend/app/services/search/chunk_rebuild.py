"""Rebuild the chunk plane into a new versioned index, swap atomically, roll back (#1232).

The steps of the search and embeddings design notes. A model switch, a
schema-version bump and a window change are all "rebuild to a spec, then swap"; nothing deletes
the index the reads hit. The long parts (copying the corpus, catch-up) are Celery work in
``tasks/chunk_rebuild_task.py``; this module owns the decisions and the cluster calls, and takes
the corpus copier as an argument so it never imports a task.

Order inside :func:`swap` (all under ``opensearch_index_structure_lock``):

1. freeze writes on the live index (``index.blocks.write``; a bulk write meeting the block
   retries, ``indexing/bulk.py`` treats ``cluster_block_exception`` as transient);
2. catch up the dirty and failed files into the new index (re-embedded; a copy run moved the
   rest with ``_reindex``, ``copy_rebuild.py``);
3. verify per-file counts and access tuples (``chunk_rebuild_verify.py``), re-copying any
   mismatch once; a remaining mismatch aborts; a copy run also proves a sample of vectors kept;
4. activate the new model (settings, ML Commons active model, live ingest pipeline);
5. ONE ``_aliases`` call moves reads and the write flag; the old index stays in the write
   alias so rewrites (ACL, erasure) still reach it during the rollback window;
6. unfreeze the old index, bump the generation counter every process keys its query-side
   spec on.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from typing import Any

from opensearchpy.exceptions import NotFoundError
from opensearchpy.exceptions import OpenSearchException

from app.core.config import settings
from app.services.embeddings.types import PROVIDER_OPENSEARCH
from app.services.opensearch_service import client as _client
from app.services.opensearch_service.alias_swap import apply_alias_actions
from app.services.opensearch_service.client import OpenSearchUnavailableError
from app.services.search import chunk_index_topology as topology
from app.services.search import chunk_rebuild_run as runs
from app.services.search import chunk_rebuild_verify as verify
from app.services.search.chunk_index_topology import ChunkIndexTarget
from app.services.search.chunk_rebuild_disk import disk_refusal
from app.services.search.chunk_rebuild_run import RUN_KIND_COPY
from app.services.search.chunk_rebuild_run import RUN_KIND_REBUILD
from app.services.search.chunk_rebuild_run import RebuildConflictError
from app.services.search.chunk_rebuild_run import RebuildRun
from app.services.search.chunk_rebuild_run import RebuildState
from app.services.search.chunking_provenance import current_chunking

logger = logging.getLogger(__name__)

#: Copies the named files from Postgres into ``target``, deleting them there when Postgres no
#: longer has them as completed files, and returns THOSE uuids. Supplied by the task layer.
Recopy = Callable[[ChunkIndexTarget, list[str]], set[str]]

_CATCH_UP_BATCH = 100


class RebuildVerificationError(RuntimeError):
    """The new index still disagrees with the live one after a re-copy; the swap is aborted."""


# --------------------------------------------------------------------------------------
# Ingest pipelines of a build (opensearch provider)
# --------------------------------------------------------------------------------------


def _os() -> Any:
    """The shared client; a rebuild step without one cannot proceed."""
    client = _client.opensearch_client
    if client is None:
        raise OpenSearchUnavailableError("OpenSearch client unavailable")
    return client


def build_pipeline_id(index: str) -> str:
    """The ingest pipeline a build of ``index`` names; the live pipeline embeds the live model."""
    return f"{settings.OPENSEARCH_NEURAL_PIPELINE}--{index}"


def _put_build_pipeline(index: str, ml_model_id: str) -> str:
    from app.services.search.pipelines import _build_neural_ingest_pipeline

    pipeline_id = build_pipeline_id(index)
    _os().ingest.put_pipeline(id=pipeline_id, body=_build_neural_ingest_pipeline(ml_model_id))
    return pipeline_id


def _delete_pipeline(pipeline_id: str | None) -> None:
    if not pipeline_id:
        return
    try:
        _os().ingest.delete_pipeline(id=pipeline_id)
    except NotFoundError:
        return


# --------------------------------------------------------------------------------------
# Start
# --------------------------------------------------------------------------------------


def begin_rebuild(
    *,
    model_name: str,
    ml_model_id: str | None,
    previous_model_name: str,
    previous_ml_model_id: str | None,
    triggered_by: int | None,
    kind: str = RUN_KIND_REBUILD,
) -> RebuildRun:
    """Create the target index, add it to the write alias, and record the run.

    The caller has migrated a legacy concrete index first (``chunk_index_migration``).

    ``kind`` is ``copy`` for a mapping-only change: the target takes the live index's own
    vector space (read from its ``_meta``, never from settings) because the vectors are moved,
    not recomputed, and the model never changes (``model_name`` is the live one).

    Raises:
        RebuildConflictError: another run holds the slot, the plane is not migrated, or the
            disk cannot hold a second copy. ``str()`` is a fixed sentence.
        OpenSearchException: a cluster call failed (the slot is released again).
    """
    from app.services.embeddings.factory import spec_for

    client = _client.opensearch_client
    current = topology.describe(client)
    live = current.live_index
    if current.legacy or live is None:
        raise RebuildConflictError("The search index has not been migrated to versioned indices.")
    refusal = disk_refusal(client, live)
    if refusal:
        raise RebuildConflictError(refusal)
    if runs.active_run() is not None:
        raise RebuildConflictError("A search index rebuild is already in progress.")

    if kind == RUN_KIND_COPY:
        copied_spec = topology.spec_from_meta(topology.index_meta(live))
        if copied_spec is None:
            raise RebuildConflictError("The live index does not record its vector space.")
        spec = copied_spec
    else:
        spec = spec_for(model_name, settings.SEARCH_EMBEDDING_PROVIDER)
    target = topology.next_index_name(topology.list_versioned_indices(client))
    run_id = str(uuid.uuid4())
    run = RebuildRun(
        run_id=run_id,
        state=RebuildState.BUILDING.value,
        source_index=live,
        target_index=target,
        model_name=model_name,
        previous_model_name=previous_model_name,
        spec=spec,
        ml_model_id=ml_model_id,
        previous_ml_model_id=previous_ml_model_id,
        build_pipeline=(
            build_pipeline_id(target)
            if spec.provider == PROVIDER_OPENSEARCH and ml_model_id
            else None
        ),
        triggered_by=triggered_by,
        kind=kind,
        # A copy moves the chunks as they are, so it chunks nothing.
        chunking=None if kind == RUN_KIND_COPY else current_chunking(),
    )
    # The durable INSERT is the claim (one active run, enforced by a unique index), taken
    # before anything is created in the cluster.
    if not runs.create_run(run):
        raise RebuildConflictError("A search index rebuild is already in progress.")
    try:
        if run.build_pipeline and ml_model_id:
            _put_build_pipeline(target, ml_model_id)
        from app.services.search.index_admin import create_versioned_index

        create_versioned_index(target, spec, ml_model_id=ml_model_id, building=True)
        apply_alias_actions(client, topology.attach_building_actions(live, target))
    except OpenSearchException:
        fail(run, "The rebuild could not create its index.")
        raise
    logger.info("Chunk rebuild %s: %s -> %s (%s)", run_id, live, target, model_name)
    return run


# --------------------------------------------------------------------------------------
# Catch-up, verify, swap
# --------------------------------------------------------------------------------------


def _freeze(index: str, frozen: bool) -> None:
    _os().indices.put_settings(index=index, body={"index": {"blocks": {"write": frozen}}})


def files_written_since(
    index: str, since_epoch: float, filters: list[dict[str, Any]] | None = None
) -> set[str]:
    """Files ``index`` holds documents for that were indexed at or after ``since_epoch``.

    ``filters`` (a tenant move's tenant clause) narrows it to one tenant's documents.

    The belt under the Redis dirty set: it reads the live index itself, so a write whose
    dirty mark was lost (a Redis blip) is still re-copied. Paged with a ``composite``
    aggregation, bounded per page.
    """
    import datetime

    since = datetime.datetime.fromtimestamp(since_epoch, datetime.UTC).isoformat()
    client = _os()
    found: set[str] = set()
    after: dict[str, Any] | None = None
    while True:
        composite: dict[str, Any] = {
            "size": 500,
            "sources": [{"file": {"terms": {"field": "file_uuid"}}}],
        }
        if after is not None:
            composite["after"] = after
        recent: dict[str, Any] = {"range": {"indexed_at": {"gte": since}}}
        response = client.search(
            index=index,
            body={
                "size": 0,
                "query": {"bool": {"filter": [recent, *filters]}} if filters else recent,
                "aggs": {"files": {"composite": composite}},
            },
        )
        agg = (response.get("aggregations") or {}).get("files") or {}
        buckets = agg.get("buckets") or []
        found.update(str(b["key"]["file"]) for b in buckets)
        after = agg.get("after_key")
        if not buckets or after is None:
            return found


def catch_up(
    run: RebuildRun,
    target: ChunkIndexTarget,
    recopy: Recopy,
    *,
    live: str,
    since: float,
    filters: list[dict[str, Any]] | None = None,
) -> int:
    """Re-copy every dirty, failed or recently written file into ``target``; returns how many.

    ``filters`` limits the index sweep to one tenant (a tenant move); the dirty set holds every
    tenant's writes, so the move's ``recopy`` skips files that are not the tenant's.
    """
    runs.requeue_failed(run.run_id)
    _os().indices.refresh(index=live)
    runs.mark_files_dirty(run.run_id, files_written_since(live, since, filters))
    copied = 0
    while batch := runs.pop_dirty(run.run_id, _CATCH_UP_BATCH):
        recopy(target, batch)
        copied += len(batch)
    return copied


def verify_and_repair(
    live: str,
    target: ChunkIndexTarget,
    recopy: Recopy,
    filters: list[dict[str, Any]] | None = None,
) -> None:
    """Compare ``live`` and ``target``; re-copy mismatches once; raise if any remain.

    ``filters`` compares only one tenant's documents (a tenant move).

    A file Postgres no longer holds as completed is a live-side orphan: ``recopy`` reports it
    and it does not block. Every other remaining difference does.
    """
    client = _os()
    for index in (live, target.index):
        client.indices.refresh(index=index)
    first = verify.mismatched_files(
        verify.file_fingerprints(client, live, filters),
        verify.file_fingerprints(client, target.index, filters),
    )
    if not first:
        return
    logger.info("Rebuild verify: re-copying %d mismatched file(s)", len(first))
    ordered = sorted(first)
    gone: set[str] = set()
    for start in range(0, len(ordered), _CATCH_UP_BATCH):
        gone |= recopy(target, ordered[start : start + _CATCH_UP_BATCH])
    client.indices.refresh(index=target.index)
    remaining = (
        verify.mismatched_files(
            verify.file_fingerprints(client, live, filters),
            verify.file_fingerprints(client, target.index, filters),
        )
        - gone
    )
    if remaining:
        raise RebuildVerificationError(
            f"{len(remaining)} file(s) still differ between the live and the rebuilt index"
        )


def _kept_vectors_or_raise(run: RebuildRun) -> None:
    """A copy run must prove the vectors came along (``chunk_rebuild_verify.vector_mismatches``)."""
    if run.kind != RUN_KIND_COPY:
        return
    bad = verify.vector_mismatches(
        _os(), run.source_index, run.target_index, before_epoch=run.started_at
    )
    if bad:
        raise RebuildVerificationError(
            f"{len(bad)} sampled document(s) lost or changed their vector in the copy"
        )


def _activate(model_name: str, ml_model_id: str | None) -> None:
    from app.services.search.model_switch import activate_embedding_model

    activate_embedding_model(model_name, ml_model_id)


def _after_generation_change() -> None:
    topology.bump_generation()
    from app.services.chat.retrieval_cache import bump_corpus_version

    bump_corpus_version()


def swap(run: RebuildRun, recopy: Recopy) -> None:
    """Steps 1-6 of the module docstring. On failure the live index is unfrozen and unchanged.

    Raises:
        RebuildVerificationError: the indices disagree after a re-copy (run marked failed).
        OpenSearchException: a cluster call failed (run marked failed).
    """
    from app.services.search.index_admin import finish_building_index

    client = _os()
    runs.set_state(run, RebuildState.SWAPPING)
    target = run.target()
    activated = False
    _freeze(run.source_index, True)
    try:
        catch_up(run, target, recopy, live=run.source_index, since=run.started_at)
        finish_building_index(run.target_index)
        verify_and_repair(run.source_index, target, recopy)
        _kept_vectors_or_raise(run)
        # A copy keeps the model, so there is nothing to activate (or to undo).
        if run.kind != RUN_KIND_COPY:
            _activate(run.model_name, run.ml_model_id)
            activated = True
        apply_alias_actions(client, topology.swap_actions(run.source_index, run.target_index))
    except (OpenSearchException, RebuildVerificationError) as exc:
        if activated:
            _activate(run.previous_model_name, run.previous_ml_model_id)
        _freeze(run.source_index, False)
        runs.set_state(run, RebuildState.FAILED, error="The rebuilt index failed verification.")
        logger.error("Chunk rebuild %s aborted before the swap: %s", run.run_id, exc)
        raise
    _freeze(run.source_index, False)
    _delete_pipeline(run.build_pipeline)
    run.build_pipeline = None
    runs.set_state(run, RebuildState.SWAPPED)
    _after_generation_change()
    logger.info("Chunk rebuild %s swapped: reads now hit %s", run.run_id, run.target_index)


# --------------------------------------------------------------------------------------
# Rollback, retention, cancel
# --------------------------------------------------------------------------------------


def rollback(run: RebuildRun, recopy: Recopy) -> None:
    """Swap back to the retained index after re-copying what was written since the swap.

    Needs the previous model to still be servable: the retained index is caught up in ITS
    space (its ``_meta.embedding``), through a build pipeline for the previous model.

    Raises:
        RebuildConflictError: the run is not in its rollback window.
    """
    if run.state != RebuildState.SWAPPED.value:
        raise RebuildConflictError(
            "Only a swapped rebuild inside its rollback window can roll back."
        )
    client = _client.opensearch_client
    old_spec = topology.spec_from_meta(topology.index_meta(run.source_index))
    if old_spec is None:
        raise RebuildConflictError("The previous index does not record its vector space.")
    pipeline = (
        _put_build_pipeline(run.source_index, run.previous_ml_model_id)
        if old_spec.provider == PROVIDER_OPENSEARCH and run.previous_ml_model_id
        else None
    )
    old_target = ChunkIndexTarget(
        index=run.source_index,
        spec=old_spec,
        ingest_pipeline=pipeline,
        provenance=runs.provenance_label(run.previous_model_name, old_spec),
    )
    _freeze(run.target_index, True)
    try:
        catch_up(run, old_target, recopy, live=run.target_index, since=run.swapped_at or 0.0)
        if run.kind != RUN_KIND_COPY:
            _activate(run.previous_model_name, run.previous_ml_model_id)
        apply_alias_actions(client, topology.swap_actions(run.target_index, run.source_index))
    except OpenSearchException:
        _freeze(run.target_index, False)
        raise
    finally:
        _delete_pipeline(pipeline)
    apply_alias_actions(client, topology.retire_actions(run.target_index))
    audit_retired(run.target_index, run.triggered_by, reason="rollback")
    runs.set_state(run, RebuildState.ROLLED_BACK)
    runs.release_active(run.run_id)
    _after_generation_change()


def retire_previous(run: RebuildRun, *, actor: int | None = None) -> None:
    """End the rollback window: delete the retained index (audited) and free the slot."""
    if run.state != RebuildState.SWAPPED.value:
        raise RebuildConflictError("There is no retained index to retire.")
    apply_alias_actions(_client.opensearch_client, topology.retire_actions(run.source_index))
    audit_retired(run.source_index, actor if actor is not None else run.triggered_by, "retention")
    runs.set_state(run, RebuildState.RETIRED)
    runs.release_active(run.run_id)


def cancel(run: RebuildRun) -> None:
    """Stop a build: its batches stand down, the half-built index is deleted."""
    if run.state != RebuildState.BUILDING.value:
        raise RebuildConflictError("Only a rebuild that is still building can be cancelled.")
    runs.set_state(run, RebuildState.CANCELLED)
    try:
        apply_alias_actions(_client.opensearch_client, topology.retire_actions(run.target_index))
    except NotFoundError:
        logger.info("Cancelled rebuild %s had no index left to delete", run.run_id)
    _delete_pipeline(run.build_pipeline)
    runs.release_active(run.run_id)


def fail(run: RebuildRun, sentence: str) -> None:
    """Abandon a run that cannot finish: delete its target, free the slot, keep the record."""
    runs.set_state(run, RebuildState.FAILED, error=sentence)
    try:
        apply_alias_actions(_client.opensearch_client, topology.retire_actions(run.target_index))
    except NotFoundError:
        logger.info("Failed rebuild %s had no index left to delete", run.run_id)
    _delete_pipeline(run.build_pipeline)
    runs.release_active(run.run_id)


def audit_retired(index: str, actor: int | None, reason: str) -> None:
    """Log and audit the deletion of a retired chunk index."""
    from app.auth.audit import audit_logger
    from app.auth.audit_events import AuditEventType
    from app.auth.audit_events import AuditOutcome

    logger.warning("Deleted chunk index %s (%s)", index, reason)
    audit_logger.log(
        event_type=AuditEventType.ADMIN_SETTINGS_CHANGE,
        outcome=AuditOutcome.SUCCESS,
        user_id=actor,
        resource_type="search_index",
        details={"action": "search_index_deleted", "index": index, "reason": reason},
    )
