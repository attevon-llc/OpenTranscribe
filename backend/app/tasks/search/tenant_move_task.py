"""Celery side of a tenant move (#978 SM-C): start, copy batches, finalize, rollback, maintain.

The decisions and cluster calls are ``services/search/tenant_move.py`` and ``tenant_move_end.py``;
this module moves the tenant's corpus. It reuses the rebuild's building blocks instead of a second
engine: the same run record and dirty lease (``chunk_rebuild_run``), the same
``TranscriptIndexingService(target_index=...)`` write path, the same page loader and structure
lock as ``chunk_rebuild_task``. Queues follow the rebuild (copy batches on ``embedding``, the rest
on ``utility``).

- **Every step is idempotent and heartbeat-marked** (``tenant_move_progress``): the hourly
  maintenance re-drives a move whose heartbeat expired (the worker that drove it is gone). A lost
  batch is re-dispatched for the files the target does not hold yet; a lost finalize or rollback is
  simply run again, because where it stands is read from ``search_tenant_space``.
- **A batch copies only the tenant's files** and skips the ones the target already holds when it
  is a re-dispatch; the dirty set holds every tenant's writes, so the catch-up's copier ignores
  files that belong to anyone else.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable
from typing import Any

from opensearchpy.exceptions import OpenSearchException

from app.core.celery import celery_app
from app.core.queues import EmbeddingPriority
from app.core.queues import UtilityPriority
from app.core.task_policy import OneShotTask
from app.services.search import chunk_rebuild
from app.services.search import chunk_rebuild_run as runs
from app.services.search import tenant_move
from app.services.search import tenant_move_db as db
from app.services.search import tenant_move_end
from app.services.search import tenant_move_progress as progress
from app.services.search.chunk_index_topology import ChunkIndexTarget
from app.services.search.chunk_rebuild_run import RUN_KIND_TENANT_MOVE
from app.services.search.chunk_rebuild_run import RebuildConflictError
from app.services.search.chunk_rebuild_run import RebuildRun
from app.services.search.chunk_rebuild_run import RebuildState
from app.tasks.search.chunk_rebuild_task import _BATCH_FILES
from app.tasks.search.chunk_rebuild_task import _SWAP_LOCK_SECONDS
from app.tasks.search.chunk_rebuild_task import _SWAP_LOCK_WAIT_SECONDS
from app.tasks.search.chunk_rebuild_task import _index_metadata
from app.tasks.search.chunk_rebuild_task import _load_by_ids
from app.tasks.search.chunk_rebuild_task import _structure_lock

logger = logging.getLogger(__name__)

Recopier = Callable[[ChunkIndexTarget, list[str]], set[str]]


def copy_tenant_files(organization_id: int | None) -> Recopier:
    """A copier for ``chunk_rebuild.catch_up`` / ``verify_and_repair`` that serves ONE tenant.

    Files of the tenant are copied from Postgres into the target. A file Postgres no longer holds,
    or holds uncompleted, is deleted from the target and reported as gone. A file that belongs to
    another tenant is reported as gone but NEVER deleted: the target index is shared with that
    tenant's own documents.
    """
    from app.services.search.indexing_service import TranscriptIndexingService

    def copy(target: ChunkIndexTarget, file_uuids: list[str]) -> set[str]:
        standing = db.file_standing(file_uuids)
        service = TranscriptIndexingService(target_index=target)
        gone: set[str] = set()
        ours: dict[int, str] = {}
        for file_uuid in file_uuids:
            found = standing.get(file_uuid)
            if found is None or (found.organization_id == organization_id and not found.completed):
                gone.add(file_uuid)
                service.delete_transcript_chunks(file_uuid)
            elif found.organization_id != organization_id:
                gone.add(file_uuid)
            else:
                ours[found.id] = file_uuid
        for file_uuid, metadata in _load_by_ids(list(ours)):
            if metadata is None:
                service.delete_transcript_chunks(file_uuid)
            else:
                _index_metadata(target, file_uuid, metadata)
        return gone

    return copy


def _dispatch_batches(run: RebuildRun, *, skip_present: bool) -> int:
    """Queue the copy batches of the tenant's completed files; returns how many."""
    org = run.organization_id
    max_id, total = db.corpus_bounds(org)
    run.total_batches = math.ceil(total / _BATCH_FILES)
    runs.save_run(run)
    runs.reset_batch_count(run.run_id)
    last_id = 0
    while batch := db.completed_ids_after(org, last_id=last_id, max_id=max_id, limit=_BATCH_FILES):
        tenant_move_batch_task.delay(run.run_id, batch, skip_present)
        last_id = batch[-1]
    if run.total_batches == 0:
        finalize_tenant_move_task.delay(run.run_id)
    return run.total_batches


@celery_app.task(
    name="search.tenant_move_start", base=OneShotTask, priority=UtilityPriority.BACKGROUND
)
def start_tenant_move_task(
    organization_id: int | None, model_name: str, triggered_by: int | None
) -> dict[str, Any]:
    """Re-validate, create the target family if needed, claim the tenant, dispatch the batches."""
    from app.db.session_utils import session_scope
    from app.services.search import space_admin

    with _structure_lock(_SWAP_LOCK_SECONDS, _SWAP_LOCK_WAIT_SECONDS) as acquired:
        if not acquired:
            return {"status": "skipped", "reason": "index_structure_lock_busy"}
        try:
            with session_scope() as session:
                request = space_admin.plan_move(
                    session,
                    organization_id,
                    model_name,
                    triggered_by,
                    served=space_admin.served_registry(),
                )
            run = tenant_move.begin_move(request)
        except (space_admin.MoveRefusedError, RebuildConflictError) as exc:
            logger.warning("Tenant move not started: %s", exc)
            return {"status": "refused", "reason": str(exc)}
    batches = _dispatch_batches(run, skip_present=False)
    return {"status": "dispatched", "run_id": run.run_id, "batches": batches}


def _present_files(index: str, organization_id: int | None, file_uuids: list[str]) -> set[str]:
    """Which of ``file_uuids`` the tenant already has documents for in ``index``."""
    client = tenant_move._os()
    response = client.search(
        index=index,
        body={
            "size": 0,
            "query": {
                "bool": {
                    "filter": [
                        {"terms": {"file_uuid": file_uuids}},
                        *tenant_move.tenant_filters(organization_id),
                    ]
                }
            },
            "aggs": {"files": {"terms": {"field": "file_uuid", "size": len(file_uuids)}}},
        },
    )
    buckets = ((response.get("aggregations") or {}).get("files") or {}).get("buckets") or []
    return {str(b["key"]) for b in buckets}


@celery_app.task(
    name="search.tenant_move_batch", base=OneShotTask, priority=EmbeddingPriority.REBUILD
)
def tenant_move_batch_task(
    run_id: str, file_ids: list[int], skip_present: bool = False
) -> dict[str, Any]:
    """Copy one batch of the tenant's files into the run's target; the last batch finalizes."""
    run = runs.load_run(run_id)
    if (
        run is None
        or run.kind != RUN_KIND_TENANT_MOVE
        or run.state != RebuildState.BUILDING.value
        or runs.active_run_id() != run_id
        or progress.stop_requested(run_id)
    ):
        return {"status": "stood_down"}
    progress.touch(run_id)
    space = db.space_by_id(run.target_space_id or 0)
    if space is None:
        return {"status": "stood_down"}
    target = tenant_move.target_of(run.target_index, space.spec)
    pages = [(u, m) for u, m in _load_by_ids(file_ids) if m is not None]
    present = (
        _present_files(run.target_index, run.organization_id, [u for u, _ in pages])
        if skip_present and pages
        else set()
    )
    failed: list[str] = []
    for file_uuid, metadata in pages:
        if file_uuid in present:
            continue
        try:
            _index_metadata(target, file_uuid, metadata)
        except Exception:
            # Retried by the catch-up before the flip; a file that fails there aborts the move.
            logger.exception("Move %s could not copy %s", run_id, file_uuid)
            failed.append(file_uuid)
    runs.record_failed(run_id, failed)
    if runs.count_batch_done(run_id) >= run.total_batches:
        finalize_tenant_move_task.delay(run_id)
    return {"status": "copied", "files": len(file_ids), "failed": len(failed)}


@celery_app.task(
    name="search.tenant_move_finalize", base=OneShotTask, priority=UtilityPriority.BACKGROUND
)
def finalize_tenant_move_task(run_id: str) -> dict[str, Any]:
    """Catch up, verify, flip; then (after the grace) collect in-flight writes. Idempotent."""
    with _structure_lock(_SWAP_LOCK_SECONDS, _SWAP_LOCK_WAIT_SECONDS) as acquired:
        if not acquired:
            return {"status": "skipped", "reason": "index_structure_lock_busy"}
        run = runs.load_run(run_id)
        if (
            run is None
            or run.kind != RUN_KIND_TENANT_MOVE
            or run.state not in (RebuildState.BUILDING.value, RebuildState.SWAPPING.value)
        ):
            return {"status": "not_finalizable"}
        try:
            outcome = tenant_move.finalize(run, copy_tenant_files(run.organization_id))
        except (
            chunk_rebuild.RebuildVerificationError,
            RebuildConflictError,
            OpenSearchException,
        ) as exc:
            logger.error("Tenant move %s failed: %s", run_id, exc)
            tenant_move.fail(run, "The move failed verification.")
            return {"status": "failed", "reason": type(exc).__name__}
    if outcome == "flipped":
        finalize_tenant_move_task.apply_async(
            args=[run_id], countdown=tenant_move.POST_FLIP_GRACE_SECONDS
        )
    return {"status": outcome, "run_id": run_id}


@celery_app.task(
    name="search.tenant_move_rollback", base=OneShotTask, priority=UtilityPriority.BACKGROUND
)
def rollback_tenant_move_task(run_id: str) -> dict[str, Any]:
    """Catch the source space up, flip back, then (after the grace) clean up. Idempotent."""
    with _structure_lock(_SWAP_LOCK_SECONDS, _SWAP_LOCK_WAIT_SECONDS) as acquired:
        if not acquired:
            return {"status": "skipped", "reason": "index_structure_lock_busy"}
        run = runs.load_run(run_id)
        if (
            run is None
            or run.kind != RUN_KIND_TENANT_MOVE
            or run.state != RebuildState.ROLLING_BACK.value
        ):
            return {"status": "not_rolling_back"}
        try:
            outcome = tenant_move_end.finalize_rollback(run, copy_tenant_files(run.organization_id))
        except (
            chunk_rebuild.RebuildVerificationError,
            RebuildConflictError,
            OpenSearchException,
        ) as exc:
            logger.error("Tenant move %s rollback failed: %s", run_id, exc)
            tenant_move_end.fail_rollback(run, "The rollback failed verification.")
            return {"status": "failed", "reason": type(exc).__name__}
    if outcome == "flipped":
        rollback_tenant_move_task.apply_async(
            args=[run_id], countdown=tenant_move.POST_FLIP_GRACE_SECONDS
        )
    return {"status": outcome, "run_id": run_id}


def _redrive(run: RebuildRun) -> str:
    """Re-drive the move that holds the slot when nothing has made progress for a while."""
    if progress.alive(run.run_id):
        return "alive"
    if run.state == RebuildState.BUILDING.value:
        if runs.done_batches(run.run_id) >= run.total_batches:
            finalize_tenant_move_task.delay(run.run_id)
            return "finalize_redispatched"
        _dispatch_batches(run, skip_present=True)
        return "batches_redispatched"
    if run.state == RebuildState.SWAPPING.value:
        finalize_tenant_move_task.delay(run.run_id)
        return "finalize_redispatched"
    if run.state == RebuildState.ROLLING_BACK.value:
        rollback_tenant_move_task.delay(run.run_id)
        return "rollback_redispatched"
    return run.state


@celery_app.task(
    name="search.tenant_move_maintain", base=OneShotTask, priority=UtilityPriority.BACKGROUND
)
def maintain_tenant_moves_task() -> dict[str, Any]:
    """Hourly: re-drive a stalled move, and end the retention window of moves that finished."""
    retired: list[str] = []
    with _structure_lock(_SWAP_LOCK_SECONDS, _SWAP_LOCK_WAIT_SECONDS) as acquired:
        if not acquired:
            return {"status": "skipped", "reason": "index_structure_lock_busy"}
        active = runs.active_run()
        redriven = _redrive(active) if active and active.kind == RUN_KIND_TENANT_MOVE else None
        now = time.time()
        for moved in db.swapped_moves():
            run = runs.load_run(moved.run_id)
            if run is None or not tenant_move_end.retention_over(run, now=now):
                continue
            try:
                tenant_move_end.retire_previous(run)
                retired.append(run.run_id)
            except (RebuildConflictError, OpenSearchException):
                logger.warning("Move %s could not end its window yet", run.run_id, exc_info=True)
    return {"status": "ok", "redriven": redriven, "retired": retired}
