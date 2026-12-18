"""Move one tenant to another vector space: begin, flip, cancel, fail (#978 SM-C).

the search phase 2 design notes. A tenant move is a reindex of ONE
tenant into another space's index family, then a flip of ``search_tenant_space``; it reuses the
rebuild machinery (``chunk_rebuild``: the run record and dirty set of ``chunk_rebuild_run``,
``catch_up`` and ``verify_and_repair`` with a tenant filter, the same Celery batches) instead of
building a second engine. What differs from a rebuild, and why:

* **No freeze.** A rebuild blocks writes on the live index for the swap. The source index is
  shared with other tenants, so a move catches up in a loop and flips; writes already in flight
  at the flip are re-copied by a second catch-up after a grace period (the dirty lease is held
  until then).
* **The flip is a row, not an alias swap.** Reads and writes resolve the tenant's space per
  request (``space_routing.resolve``), so the compare-and-set on ``search_tenant_space.generation``
  is the swap. Aliases only change when a new space's family is created.
* **Reads never change before the flip.** While the move runs the tenant keeps reading and
  writing its source space with its source model; only a failed served-model check turns a space
  BM25-only (``SpaceHandle.semantic_available``), and no query is ever embedded by another space's
  model.
* **Other tenants share both spaces**, so every comparison and every delete carries the tenant
  clause, and the move's copy skips files that belong to anyone else.

This module owns the start, the flip and the abort paths; ``tenant_move_end.py`` owns rollback and
retention. Celery drives both (``tasks/tenant_move_task.py``).
"""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any

from opensearchpy.exceptions import NotFoundError

from app.services.embeddings.space import SpaceIdentity
from app.services.embeddings.types import PROVIDER_REMOTE
from app.services.embeddings.types import EmbeddingSpec
from app.services.opensearch_service import client as _client
from app.services.opensearch_service.alias_swap import apply_alias_actions
from app.services.opensearch_service.client import OpenSearchUnavailableError
from app.services.search import chunk_index_topology as topology
from app.services.search import chunk_rebuild
from app.services.search import chunk_rebuild_run as runs
from app.services.search import tenant_move_db as db
from app.services.search import tenant_move_progress as progress
from app.services.search.chunk_index_topology import ChunkIndexTarget
from app.services.search.chunk_rebuild import Recopy
from app.services.search.chunk_rebuild_run import RUN_KIND_TENANT_MOVE
from app.services.search.chunk_rebuild_run import RebuildConflictError
from app.services.search.chunk_rebuild_run import RebuildRun
from app.services.search.chunk_rebuild_run import RebuildState
from app.services.search.chunking_provenance import current_chunking
from app.services.search.space_routing import resolve
from app.services.search.space_routing import target_family
from app.services.search.tenant_scope import org_filter_clauses

logger = logging.getLogger(__name__)

#: Seconds between the flip and the catch-up that collects writes still in flight at the flip.
POST_FLIP_GRACE_SECONDS = 60


@dataclass(frozen=True)
class MoveRequest:
    """What an accepted request names (``space_admin`` builds it from the served registry).

    Attributes:
        organization_id: The tenant (``None`` = the personal scope).
        model_name: Catalog name of the target model.
        space_identity: The served model's pinned identity (it names the target space).
        triggered_by: The admin's user id.
    """

    organization_id: int | None
    model_name: str
    space_identity: SpaceIdentity
    triggered_by: int | None

    @property
    def space_key(self) -> str:
        """The space's key."""
        return self.space_identity.space_key()

    @property
    def spec(self) -> EmbeddingSpec:
        """The embedding spec of the space's model."""
        from app.services.embeddings.factory import spec_for

        return spec_for(self.model_name, PROVIDER_REMOTE)


def tenant_filters(organization_id: int | None) -> list[dict[str, Any]]:
    """The tenant clause of every OpenSearch read and delete of a move."""
    return org_filter_clauses(organization_id)


def _os() -> Any:
    client = _client.opensearch_client
    if client is None:
        raise OpenSearchUnavailableError("OpenSearch client unavailable")
    return client


def target_of(index: str, space_spec: dict[str, Any]) -> ChunkIndexTarget:
    """Where a copy writes into ``index``, in the vector space ``space_spec`` describes."""
    spec = topology.spec_from_meta({"embedding": space_spec})
    if spec is None:
        raise RebuildConflictError("The vector space does not record its model.")
    return ChunkIndexTarget(
        index=index,
        spec=spec,
        ingest_pipeline=None,
        provenance=runs.provenance_label(spec.model, spec),
        space_stamp=runs.space_stamp_of(index),
    )


# --------------------------------------------------------------------------------------
# Start
# --------------------------------------------------------------------------------------


def _ensure_family(request: MoveRequest) -> tuple[db.SpaceRow, str, bool]:
    """The target space's row and live index, creating both for a model no tenant uses yet.

    A space whose identity is the original family's routes there (``space_routing.target_family``),
    so that family's own live index is the target and nothing is created.

    Returns:
        ``(space row, its live concrete index, whether the index was created now)``.

    Raises:
        RebuildConflictError: the original family is the target and has no live index.
    """
    from app.services.search.index_admin import create_versioned_index

    client = _os()
    spec = request.spec
    key = request.space_key
    spec_dict = {**topology.spec_to_meta(spec), **request.space_identity.meta_keys()}
    row = db.open_space(key, spec_dict)
    family = target_family(request.organization_id, key, spec_dict)
    live = topology.describe(client, family).live_index
    if family is None and live is None:
        raise RebuildConflictError("The search index has not been migrated to versioned indices.")
    if live is not None:
        return row, live, False
    index = topology.next_index_name(topology.list_versioned_indices(client, key), space_key=key)
    # Nobody reads the new family yet, so it takes the bulk-load settings until the flip.
    create_versioned_index(index, spec, building=True, identity=request.space_identity)
    apply_alias_actions(client, topology.create_actions(index, key))
    logger.info("Created vector space family %s (%s)", index, key)
    return row, index, True


def begin_move(request: MoveRequest) -> RebuildRun:
    """Create the target family if needed, claim the tenant and the slot, record the run.

    The source family is whatever ``space_routing.resolve`` says the tenant reads today (the
    original family, or a named one).

    Raises:
        RebuildConflictError: the tenant already uses the space or has a move open, another run
            holds the slot, or the source has no live index. ``str()`` is a fixed sentence.
        OpenSearchException: a cluster call failed (what was created is removed again).
    """
    org = request.organization_id
    db.pin_tenant(org)  # organizations that would follow the personal row stay where they are
    bump_tenants(org)
    tenant = db.tenant(org)
    if tenant is None:
        raise RebuildConflictError("The tenant has no search space assigned.")
    if tenant.space_key == request.space_key:
        raise RebuildConflictError("The tenant already uses that embedding model.")
    if db.open_move_run_id(org) is not None:
        raise RebuildConflictError("A move of this tenant is already in progress or retained.")
    source = db.space_by_id(tenant.space_id)
    client = _os()
    source_index = topology.live_index(client, resolve(org).family)
    if source is None or source_index is None:
        raise RebuildConflictError("The tenant's current search index could not be found.")
    if runs.active_run() is not None:
        raise RebuildConflictError("A search index rebuild or move is already in progress.")

    target_space, target_index, created = _ensure_family(request)
    run = RebuildRun(
        run_id=str(uuid.uuid4()),
        state=RebuildState.BUILDING.value,
        source_index=source_index,
        target_index=target_index,
        model_name=request.model_name,
        previous_model_name=source.spec.get("model", tenant.space_key),
        spec=request.spec,
        ml_model_id=None,
        previous_ml_model_id=None,
        build_pipeline=None,
        triggered_by=request.triggered_by,
        kind=RUN_KIND_TENANT_MOVE,
        organization_id=org,
        source_space_id=tenant.space_id,
        target_space_id=target_space.id,
        chunking=current_chunking(),
    )
    # The durable INSERT is the claim (one slot, one open move per tenant), taken before the
    # tenant is marked pending.
    claimed = False
    try:
        claimed = runs.create_run(run)
    except Exception:
        _discard_new_family(target_space, created)
        raise
    if not claimed or not db.claim_pending(org, target_space.id, request.triggered_by):
        if claimed:
            _release(run)
        _discard_new_family(target_space, created)
        raise RebuildConflictError("A search index rebuild or move is already in progress.")
    bump_tenants(org)
    progress.touch(run.run_id)
    logger.info("Tenant move %s: %s -> %s (tenant %s)", run.run_id, source_index, target_index, org)
    return run


def _release(run: RebuildRun) -> None:
    runs.set_state(run, RebuildState.FAILED, error="The move could not claim its tenant.")
    runs.release_active(run.run_id)
    progress.clear(run.run_id)


def _discard_new_family(space: db.SpaceRow, created: bool) -> None:
    """Remove a named family this request created and no tenant ever used."""
    if created:
        drop_family(space.space_key)


def bump_tenants(organization_id: int | None, *more: int) -> None:
    """Invalidate the per-process cache of every tenant whose row just changed."""
    from app.services.search import tenant_space_cache

    tenant_space_cache.bump_generation(organization_id)
    for other in more:
        tenant_space_cache.bump_generation(other)


def drop_family(space_key: str) -> None:
    """Delete every index of a named family (it holds no tenant) and mark its space retired."""
    client = _os()
    for index in topology.list_versioned_indices(client, space_key):
        try:
            apply_alias_actions(client, topology.retire_actions(index))
        except NotFoundError:
            logger.info("Index %s was already gone", index)
        chunk_rebuild.audit_retired(index, None, reason="unused_space")
    db.set_space_state(space_key, "retired")


# --------------------------------------------------------------------------------------
# Copy, catch-up, flip
# --------------------------------------------------------------------------------------


def converge(
    run: RebuildRun, recopy: Recopy, *, source: str, target: ChunkIndexTarget, verify: bool
) -> None:
    """Bring ``target`` level with ``source`` for the run's tenant: catch up, then verify.

    ``verify`` compares per-file counts and access tuples (and re-copies a mismatch once). It is
    only valid while ``source`` is still the truth: after a flip the retained copy goes stale by
    design, so the post-flip pass only collects the writes that were in flight.
    """
    filters = tenant_filters(run.organization_id)
    chunk_rebuild.catch_up(run, target, recopy, live=source, since=run.started_at, filters=filters)
    if verify:
        chunk_rebuild.verify_and_repair(source, target, recopy, filters)


def _flipped(run: RebuildRun) -> bool:
    tenant = db.tenant(run.organization_id)
    return (
        tenant is not None
        and tenant.space_id == run.target_space_id
        and tenant.pending_space_id is None
    )


def finalize(run: RebuildRun, recopy: Recopy) -> str:
    """Catch up, verify, flip; then (called again after the grace) collect the in-flight writes.

    Re-entrant by construction: whether the flip happened is read from ``search_tenant_space``,
    never remembered, so a worker restart anywhere in here resumes at the right step.

    Returns:
        ``"flipped"`` right after the flip (the caller schedules the post-flip pass after
        :data:`POST_FLIP_GRACE_SECONDS`), ``"swapped"`` when the move is complete.

    Raises:
        chunk_rebuild.RebuildVerificationError: the tenant's documents still differ after a re-copy.
        RebuildConflictError: the tenant changed under the move.
        OpenSearchException: a cluster call failed.
    """
    if run.kind != RUN_KIND_TENANT_MOVE or run.target_space_id is None:
        raise RebuildConflictError("That run is not a tenant move.")
    if run.state == RebuildState.BUILDING.value:
        runs.set_state(run, RebuildState.SWAPPING)
    progress.touch(run.run_id)
    source_space = db.space_by_id(run.source_space_id or 0)
    target_space = db.space_by_id(run.target_space_id)
    if source_space is None or target_space is None:
        raise RebuildConflictError("A space of the move no longer exists.")
    target = target_of(run.target_index, target_space.spec)

    if not _flipped(run):
        converge(run, recopy, source=run.source_index, target=target, verify=True)
        if target_space.state == "building":
            from app.services.search.index_admin import finish_building_index

            finish_building_index(run.target_index)
        _flip(run)
        return "flipped"

    converge(run, recopy, source=run.source_index, target=target, verify=False)
    _os().indices.refresh(index=run.target_index)
    runs.set_state(run, RebuildState.SWAPPED)
    runs.release_active(run.run_id)
    progress.clear(run.run_id)
    after_flip()
    logger.info(
        "Tenant move %s complete: tenant %s reads %s",
        run.run_id,
        run.organization_id,
        run.target_index,
    )
    return "swapped"


def _flip(run: RebuildRun) -> None:
    tenant = db.tenant(run.organization_id)
    if tenant is None or tenant.pending_space_id != run.target_space_id:
        raise RebuildConflictError("The tenant is no longer waiting for this move.")
    result = db.flip(
        run.organization_id, tenant.generation, target_space_id=run.target_space_id or 0
    )
    if not result.applied:
        raise RebuildConflictError("The tenant changed space while the move was running.")
    run.swapped_at = time.time()
    runs.save_run(run)
    bump_tenants(run.organization_id, *result.pinned_organizations)
    after_flip()


def after_flip() -> None:
    """Bump the chat corpus version so cached retrievals from before the flip are dropped."""
    from app.services.chat.retrieval_cache import bump_corpus_version

    bump_corpus_version()


# --------------------------------------------------------------------------------------
# Abort paths
# --------------------------------------------------------------------------------------


def delete_tenant_documents(space_key: str | None, organization_id: int | None) -> int:
    """Delete one tenant's documents from one family and prove none remain.

    Returns:
        How many documents were deleted.

    Raises:
        RebuildConflictError: documents remain after the delete (the caller retries later).
        OpenSearchException: a cluster call failed.
    """
    client = _os()
    alias = topology.write_alias(space_key)
    query = {"query": {"bool": {"filter": tenant_filters(organization_id)}}}
    deleted = 0
    try:
        for _ in range(3):
            client.indices.refresh(index=alias)
            response = client.delete_by_query(
                index=alias, body=query, refresh=True, conflicts="proceed"
            )
            deleted += int(response.get("deleted", 0))
            if int(client.count(index=alias, body=query)["count"]) == 0:
                return deleted
    except NotFoundError:
        return deleted
    raise RebuildConflictError("Documents of the tenant remain in the old search space.")


def _discard_target(run: RebuildRun) -> None:
    """Remove what a move that never flipped put into its target family."""
    if run.target_space_id is None:
        return
    space = db.space_by_id(run.target_space_id)
    if space is None:
        return
    family = topology.space_key_of_index(run.target_index)
    if family is not None and space.state == "building" and db.tenants_on(space.id) == 0:
        drop_family(family)  # no tenant ever used it
        return
    try:
        delete_tenant_documents(family, run.organization_id)
    except RebuildConflictError:
        logger.warning("Move %s left tenant documents in %s", run.run_id, space.space_key)


def _abandon(run: RebuildRun, state: RebuildState, sentence: str | None) -> None:
    """End a move that never flipped.

    The run leaves the slot LAST, so a new move of the same tenant cannot claim it while the old
    copy is still being removed.
    """
    try:
        _discard_target(run)
    finally:
        if run.target_space_id is not None:
            db.clear_pending(run.organization_id, run.target_space_id)
        bump_tenants(run.organization_id)
        runs.set_state(run, state, error=sentence)
        runs.release_active(run.run_id)
        progress.clear(run.run_id)


def cancel(run: RebuildRun) -> None:
    """Stop a move that is still building: its copy in the target is removed, the tenant stays.

    Raises:
        RebuildConflictError: the run is past its build (a flip may be imminent).
    """
    if run.state != RebuildState.BUILDING.value:
        raise RebuildConflictError("Only a move that is still building can be cancelled.")
    progress.request_stop(run.run_id)
    _abandon(run, RebuildState.CANCELLED, None)


def fail(run: RebuildRun, sentence: str) -> None:
    """Abandon a move that cannot finish before its flip; the tenant keeps its current space."""
    if _flipped(run):
        # After the flip the move is kept (a rollback may still be wanted); the run just ends.
        runs.set_state(run, RebuildState.SWAPPED, error=sentence)
        runs.release_active(run.run_id)
        progress.clear(run.run_id)
        return
    _abandon(run, RebuildState.FAILED, sentence)
