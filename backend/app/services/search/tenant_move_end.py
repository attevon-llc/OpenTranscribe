"""How a tenant move ends: roll back inside the window, or retire the retained copy (#978 SM-C).

``docs/design/v080_search_phase2_plan.md`` section 10.5, steps 6 and 7. The start, the flip and
the abort paths are ``tenant_move.py``.

* **Retention.** After the flip the tenant's documents stay in the source space for
  ``SEARCH_INDEX_ROLLBACK_RETENTION_HOURS``. Every rewrite (ACL, availability, rename, erasure)
  reaches them through ``transcript_chunks_all``. When the window ends, :func:`retire_previous`
  deletes them with the tenant clause, proves the residual is 0, audits it, and, when the source
  family holds no tenant and no other retained copy, deletes the family too.
* **Rollback** is a flip back. The source copy lags by whatever was written after the flip, so
  the files written to the target since then are re-embedded into the SOURCE with the source
  model (``catch_up`` over the target's own index), verified, and only then flipped; the copy in
  the target is deleted afterwards. That needs the source model still served, which the admin
  service checks before it asks.
"""

from __future__ import annotations

import logging
import time

from app.core.config import settings
from app.services.embeddings.types import PROVIDER_REMOTE
from app.services.search import chunk_index_topology as topology
from app.services.search import chunk_rebuild
from app.services.search import chunk_rebuild_run as runs
from app.services.search import tenant_move as move
from app.services.search import tenant_move_db as db
from app.services.search import tenant_move_progress as progress
from app.services.search.chunk_rebuild import Recopy
from app.services.search.chunk_rebuild_run import RUN_KIND_TENANT_MOVE
from app.services.search.chunk_rebuild_run import RebuildConflictError
from app.services.search.chunk_rebuild_run import RebuildRun
from app.services.search.chunk_rebuild_run import RebuildState

logger = logging.getLogger(__name__)

SLOT_BUSY = "A search index rebuild or move is already in progress."


def _require_move(run: RebuildRun) -> None:
    if (
        run.kind != RUN_KIND_TENANT_MOVE
        or run.source_space_id is None
        or run.target_space_id is None
    ):
        raise RebuildConflictError("That run is not a tenant move.")


def begin_rollback(run: RebuildRun, actor: int | None) -> None:
    """Take the slot and the tenant for a rollback of a move inside its window.

    Raises:
        RebuildConflictError: the run is not in its window, the tenant is no longer on the moved-to
            space, the source space is gone, per-tenant embedding needs the remote provider, or
            another run holds the slot. ``str()`` is a fixed sentence.
    """
    _require_move(run)
    if run.state != RebuildState.SWAPPED.value:
        raise RebuildConflictError("Only a move inside its retention window can be rolled back.")
    if settings.SEARCH_EMBEDDING_PROVIDER != PROVIDER_REMOTE:
        raise RebuildConflictError("Rolling back needs the remote embedding provider.")
    tenant = db.tenant(run.organization_id)
    if (
        tenant is None
        or tenant.space_id != run.target_space_id
        or tenant.pending_space_id is not None
    ):
        raise RebuildConflictError("The tenant is no longer on the space this move chose.")
    source = db.space_by_id(run.source_space_id or 0)
    if source is None or source.state != "live":
        raise RebuildConflictError("The previous search space is no longer available.")
    if not runs.reacquire(run, RebuildState.ROLLING_BACK):
        raise RebuildConflictError(SLOT_BUSY)
    if not db.claim_pending(run.organization_id, source.id, actor):
        runs.set_state(run, RebuildState.SWAPPED)
        runs.release_active(run.run_id)
        raise RebuildConflictError("The tenant is already waiting for another move.")
    move.bump_tenants(run.organization_id)
    progress.touch(run.run_id)


def _flipped_back(run: RebuildRun) -> bool:
    tenant = db.tenant(run.organization_id)
    return (
        tenant is not None
        and tenant.space_id == run.source_space_id
        and tenant.pending_space_id is None
    )


def finalize_rollback(run: RebuildRun, recopy: Recopy) -> str:
    """Catch the source up, verify, flip back; later (after the grace) sweep and clean up.

    Re-entrant like :func:`tenant_move.finalize`: where it stands is read from the tenant row.

    Returns:
        ``"flipped"`` right after the flip back, ``"rolled_back"`` when complete.
    """
    _require_move(run)
    progress.touch(run.run_id)
    source = db.space_by_id(run.source_space_id or 0)
    if source is None:
        raise RebuildConflictError("The previous search space is no longer available.")
    old_target = move.target_of(run.source_index, source.spec)
    filters = move.tenant_filters(run.organization_id)
    since = run.swapped_at or run.started_at

    if not _flipped_back(run):
        chunk_rebuild.catch_up(
            run, old_target, recopy, live=run.target_index, since=since, filters=filters
        )
        chunk_rebuild.verify_and_repair(run.target_index, old_target, recopy, filters)
        tenant = db.tenant(run.organization_id)
        if tenant is None or tenant.pending_space_id != source.id:
            raise RebuildConflictError("The tenant is no longer waiting for this rollback.")
        result = db.flip(run.organization_id, tenant.generation, target_space_id=source.id)
        if not result.applied:
            raise RebuildConflictError("The tenant changed space while the rollback was running.")
        move.bump_tenants(run.organization_id, *result.pinned_organizations)
        move.after_flip()
        return "flipped"

    chunk_rebuild.catch_up(
        run, old_target, recopy, live=run.target_index, since=since, filters=filters
    )
    _end_target_copy(run)
    runs.set_state(run, RebuildState.ROLLED_BACK)
    runs.release_active(run.run_id)
    progress.clear(run.run_id)
    move.after_flip()
    logger.info(
        "Tenant move %s rolled back: tenant %s reads %s",
        run.run_id,
        run.organization_id,
        run.source_index,
    )
    return "rolled_back"


def fail_rollback(run: RebuildRun, sentence: str) -> None:
    """A rollback that cannot finish before its flip returns the move to its window."""
    if _flipped_back(run):
        runs.set_state(run, RebuildState.ROLLED_BACK, error=sentence)
    else:
        if run.source_space_id is not None:
            db.clear_pending(run.organization_id, run.source_space_id)
        move.bump_tenants(run.organization_id)
        runs.set_state(run, RebuildState.SWAPPED, error=sentence)
    runs.release_active(run.run_id)
    progress.clear(run.run_id)


# --------------------------------------------------------------------------------------
# Removing a copy
# --------------------------------------------------------------------------------------


def _audit_documents(
    space_key: str | None, organization_id: int | None, deleted: int, reason: str
) -> None:
    from app.auth.audit import audit_logger
    from app.auth.audit_events import AuditEventType
    from app.auth.audit_events import AuditOutcome

    audit_logger.log(
        event_type=AuditEventType.ADMIN_SETTINGS_CHANGE,
        outcome=AuditOutcome.SUCCESS,
        user_id=None,
        resource_type="search_index",
        details={
            "action": "search_tenant_documents_deleted",
            "space": space_key or "original",
            "documents": deleted,
            "reason": reason,
        },
        organization_id=organization_id,
    )


def _retire_space_if_unused(space_id: int | None, family: str | None, *, ignoring: str) -> None:
    """Delete a named family that no tenant uses and no other retained copy sits in.

    The original family is never deleted (every install has it, and it is a valid target again).
    ``ignoring`` is the run being ended, whose retained copy was just removed.
    """
    if family is None or space_id is None:
        return
    if db.tenants_on(space_id) > 0:
        return
    for other in db.swapped_moves():
        if other.run_id != ignoring and space_id in (other.source_space_id, other.target_space_id):
            return
    space = db.space_by_id(space_id)
    if space is None or space.state == "retired":
        return
    db.set_space_state(space.space_key, "retiring")
    move.drop_family(space.space_key)


def _end_target_copy(run: RebuildRun) -> None:
    """After a rollback: the tenant's documents in the moved-to space are removed."""
    family = topology.space_key_of_index(run.target_index)
    deleted = move.delete_tenant_documents(family, run.organization_id)
    _audit_documents(family, run.organization_id, deleted, "rollback")
    _retire_space_if_unused(run.target_space_id, family, ignoring=run.run_id)


def retention_over(run: RebuildRun, *, now: float | None = None) -> bool:
    """Whether a swapped move's window has ended."""
    ends = run.retention_ends_at
    return ends is not None and (now if now is not None else time.time()) >= ends


def retire_previous(run: RebuildRun, *, actor: int | None = None) -> None:
    """End the window: delete the tenant's retained documents (audited) and free the space.

    Raises:
        RebuildConflictError: the run is not swapped, the tenant lives in the source space again
            (nothing may be deleted there), or documents remain after the delete (retried later).
    """
    _require_move(run)
    if run.state != RebuildState.SWAPPED.value:
        raise RebuildConflictError("There is no retained copy to retire.")
    tenant = db.tenant(run.organization_id)
    if tenant is None or tenant.space_id == run.source_space_id:
        raise RebuildConflictError("The tenant reads the previous space; its documents stay.")
    family = topology.space_key_of_index(run.source_index)
    deleted = move.delete_tenant_documents(family, run.organization_id)
    _audit_documents(family, run.organization_id, deleted, "retention")
    _retire_space_if_unused(run.source_space_id, family, ignoring=run.run_id)
    runs.set_state(run, RebuildState.RETIRED)
    logger.info("Tenant move %s retired: %d retained document(s) deleted", run.run_id, deleted)
