"""Celery side of a chunk-index rebuild (#1232): start, copy, swap, roll back, retire.

Decisions and cluster calls live in ``services/search/chunk_rebuild.py``; this module moves
the corpus. Queues follow the plan (section 3.3): the copy batches run on ``embedding`` (they
embed), the start, swap, rollback and hourly maintenance on ``utility``.

- **Batches carry their own ids** (``tasks/CLAUDE.md``, #1337): the start task pages Postgres
  by keyset inside its dispatch loop, ``_BATCH_FILES`` ids per message.
- **Batches of a cancelled or superseded run stand down**: each one checks that its run still
  holds the active slot and is still building.
- **No session spans OpenSearch work**: ids are read in short sessions, file metadata through
  ``reindex_task._load_reindex_page`` (which returns plain dicts), and indexing runs with no
  session open.
"""

from __future__ import annotations

import functools
import logging
import math
import time
from contextlib import AbstractContextManager
from typing import Any

from opensearchpy.exceptions import OpenSearchException

from app.core.celery import celery_app
from app.core.queues import EmbeddingPriority
from app.core.queues import UtilityPriority
from app.db.session_utils import session_scope
from app.services.search import chunk_rebuild
from app.services.search import chunk_rebuild_run as runs
from app.services.search.chunk_index_topology import ChunkIndexTarget
from app.services.search.chunk_rebuild_run import RebuildState
from app.services.search.chunking_settings import ChunkParams

logger = logging.getLogger(__name__)

#: Files per build batch (the fan-out payload bound).
_BATCH_FILES = 25

#: The swap holds the structure lock through catch-up and verify; sized well above both.
_SWAP_LOCK_SECONDS = 1800
_SWAP_LOCK_WAIT_SECONDS = 60


def _structure_lock(timeout: int, wait: int) -> AbstractContextManager[bool]:
    from app.tasks.reindex_index_ops import index_structure_lock_key
    from app.utils.task_lock import task_lock_manager

    return task_lock_manager.acquire_lock(
        index_structure_lock_key(), timeout=timeout, blocking_timeout=wait
    )


def _completed_ids_after(last_id: int, max_id: int, limit: int) -> list[int]:
    from app.models.media import FileStatus
    from app.models.media import MediaFile

    with session_scope() as db:
        rows = (
            db.query(MediaFile.id)
            .filter(
                MediaFile.status == FileStatus.COMPLETED,
                MediaFile.id > last_id,
                MediaFile.id <= max_id,
            )
            .order_by(MediaFile.id)
            .limit(limit)
            .all()
        )
    return [int(row[0]) for row in rows]


def _corpus_bounds() -> tuple[int, int]:
    """``(highest completed file id, how many completed files up to it)`` at this instant.

    Files completed later are written by the ordinary path and reach the new index through the
    dirty set, so the copy has a fixed size and a fixed batch count.
    """
    from sqlalchemy import func

    from app.models.media import FileStatus
    from app.models.media import MediaFile

    with session_scope() as db:
        max_id, count = (
            db.query(func.max(MediaFile.id), func.count(MediaFile.id))
            .filter(MediaFile.status == FileStatus.COMPLETED)
            .one()
        )
    return int(max_id or 0), int(count or 0)


def _index_metadata(
    target: ChunkIndexTarget,
    file_uuid: str,
    metadata: dict[str, Any],
    chunking: ChunkParams | None = None,
) -> None:
    from app.services.search.indexing_service import TranscriptIndexingService

    TranscriptIndexingService(target_index=target).reindex_transcript(
        file_id=metadata["file_id"],
        file_uuid=file_uuid,
        user_id=metadata["user_id"],
        segments=metadata["segments"],
        title=metadata["title"],
        speakers=metadata["speakers"],
        tags=metadata["tags"],
        upload_time=metadata["upload_time"],
        language=metadata["language"],
        content_type=metadata["content_type"],
        duration=metadata["duration"],
        file_size=metadata["file_size"],
        collection_ids=metadata["collection_ids"],
        accessible_user_ids=metadata.get("accessible_user_ids"),
        organization_id=metadata.get("organization_id"),
        availability=metadata["availability"],
        chunking=chunking,
    )


def _run_chunking(run: runs.RebuildRun) -> ChunkParams | None:
    """The chunking the run recorded when it started, so every batch builds with the same values.

    ``None`` for a run recorded before the field: its batches resolve the setting themselves.
    """
    recorded = run.chunking
    if not recorded:
        return None
    return ChunkParams(
        target_words=int(recorded["target_words"]["value"]),
        overlap_words=int(recorded["overlap_words"]["value"]),
    )


def _load_by_ids(file_ids: list[int]) -> list[tuple[str, dict[str, Any] | None]]:
    from app.models.media import MediaFile
    from app.tasks.reindex_task import _load_reindex_page

    page = _load_reindex_page(file_ids)
    with session_scope() as db:
        owners: dict[str, int] = {
            str(uuid_): int(user_id)
            for uuid_, user_id in db.query(MediaFile.uuid, MediaFile.user_id)
            .filter(MediaFile.id.in_(file_ids))
            .all()
        }
    for file_uuid, metadata in page:
        if metadata is not None:
            metadata["user_id"] = owners[file_uuid]
    return page


def copy_files_into(
    target: ChunkIndexTarget, file_uuids: list[str], chunking: ChunkParams | None = None
) -> set[str]:
    """Copy files from Postgres into ``target``; delete there the ones Postgres no longer has.

    Returns:
        The uuids that are not completed files in Postgres (deleted from ``target``).

    Raises:
        Exception: an indexing failure propagates; the swap that called this aborts.
    """
    from app.models.media import FileStatus
    from app.models.media import MediaFile
    from app.services.search.indexing_service import TranscriptIndexingService

    with session_scope() as db:
        rows = (
            db.query(MediaFile.id, MediaFile.uuid)
            .filter(MediaFile.uuid.in_(file_uuids), MediaFile.status == FileStatus.COMPLETED)
            .all()
        )
    found = {str(uuid_) for _, uuid_ in rows}
    gone = set(file_uuids) - found
    service = TranscriptIndexingService(target_index=target)
    for file_uuid in sorted(gone):
        service.delete_transcript_chunks(file_uuid)
    for file_uuid, metadata in _load_by_ids([int(file_id) for file_id, _ in rows]):
        if metadata is None:
            service.delete_transcript_chunks(file_uuid)
        else:
            _index_metadata(target, file_uuid, metadata, chunking)
    return gone


@celery_app.task(name="search.chunk_rebuild_start", priority=UtilityPriority.BACKGROUND)
def start_chunk_rebuild_task(
    model_name: str,
    ml_model_id: str | None,
    triggered_by: int | None,
    kind: str = runs.RUN_KIND_REBUILD,
) -> dict[str, Any]:
    """Migrate a legacy index if needed, create the target, then dispatch the copy batches.

    ``kind="copy"`` (``services/search/copy_rebuild.py``) moves the documents with ``_reindex``
    instead of re-embedding them from Postgres; ``model_name`` is then the live model.
    """
    from app.services.search.chunk_index_migration import migrate_legacy_index
    from app.services.search.ml_model_service import get_ml_model_service
    from app.services.search.settings_service import get_search_embedding_model

    with _structure_lock(_SWAP_LOCK_SECONDS, _SWAP_LOCK_WAIT_SECONDS) as acquired:
        if not acquired:
            return {"status": "skipped", "reason": "index_structure_lock_busy"}
        migrate_legacy_index()
        previous = get_search_embedding_model()
        previous_ml = get_ml_model_service().get_active_model_id() if ml_model_id else None
        try:
            run = chunk_rebuild.begin_rebuild(
                model_name=model_name,
                ml_model_id=ml_model_id,
                previous_model_name=previous,
                previous_ml_model_id=previous_ml,
                triggered_by=triggered_by,
                kind=kind,
            )
        except runs.RebuildConflictError as e:
            logger.warning("Chunk rebuild not started: %s", e)
            return {"status": "refused", "reason": str(e)}

    if run.kind == runs.RUN_KIND_COPY:
        from app.tasks.chunk_copy_task import begin_copy

        return begin_copy(run)

    max_id, total_files = _corpus_bounds()
    run.total_batches = math.ceil(total_files / _BATCH_FILES)
    runs.save_run(run)
    last_id = 0
    while batch := _completed_ids_after(last_id, max_id, _BATCH_FILES):
        chunk_rebuild_batch_task.delay(run.run_id, batch)
        last_id = batch[-1]
    if run.total_batches == 0:
        finalize_chunk_rebuild_task.delay(run.run_id)
    return {"status": "dispatched", "run_id": run.run_id, "batches": run.total_batches}


@celery_app.task(name="search.chunk_rebuild_batch", priority=EmbeddingPriority.REBUILD)
def chunk_rebuild_batch_task(run_id: str, file_ids: list[int]) -> dict[str, Any]:
    """Copy one batch into the run's target index; the last batch triggers the swap."""
    run = runs.load_run(run_id)
    if (
        run is None
        or run.kind == runs.RUN_KIND_TENANT_MOVE
        or run.state != RebuildState.BUILDING.value
        or runs.active_run_id() != run_id
    ):
        return {"status": "stood_down"}
    target = run.target()
    chunking = _run_chunking(run)
    failed: list[str] = []
    for file_uuid, metadata in _load_by_ids(file_ids):
        if metadata is None:
            continue
        try:
            _index_metadata(target, file_uuid, metadata, chunking)
        except Exception:
            # Retried by the catch-up before the swap; a file that fails there aborts it.
            logger.exception("Rebuild %s could not copy %s", run_id, file_uuid)
            failed.append(file_uuid)
    runs.record_failed(run_id, failed)
    if runs.count_batch_done(run_id) >= run.total_batches:
        finalize_chunk_rebuild_task.delay(run_id)
    return {"status": "copied", "files": len(file_ids), "failed": len(failed)}


@celery_app.task(name="search.chunk_rebuild_finalize", priority=UtilityPriority.BACKGROUND)
def finalize_chunk_rebuild_task(run_id: str) -> dict[str, Any]:
    """Catch up, verify and swap. Idempotent: only a BUILDING run is swapped."""
    with _structure_lock(_SWAP_LOCK_SECONDS, _SWAP_LOCK_WAIT_SECONDS) as acquired:
        if not acquired:
            return {"status": "skipped", "reason": "index_structure_lock_busy"}
        run = runs.load_run(run_id)
        if (
            run is None
            or run.kind == runs.RUN_KIND_TENANT_MOVE
            or (run.state != RebuildState.BUILDING.value)
        ):
            return {"status": "not_building"}
        try:
            chunk_rebuild.swap(run, functools.partial(copy_files_into, chunking=_run_chunking(run)))
        except (chunk_rebuild.RebuildVerificationError, OpenSearchException) as exc:
            chunk_rebuild.fail(run, "The rebuilt index failed verification.")
            return {"status": "failed", "reason": type(exc).__name__}
    return {"status": "swapped", "live": run.target_index}


@celery_app.task(name="search.chunk_rebuild_rollback", priority=UtilityPriority.BACKGROUND)
def rollback_chunk_rebuild_task(run_id: str) -> dict[str, Any]:
    """Swap back to the retained index after re-copying what changed since the swap."""
    with _structure_lock(_SWAP_LOCK_SECONDS, _SWAP_LOCK_WAIT_SECONDS) as acquired:
        if not acquired:
            return {"status": "skipped", "reason": "index_structure_lock_busy"}
        run = runs.load_run(run_id)
        if run is None or run.kind == runs.RUN_KIND_TENANT_MOVE:
            return {"status": "unknown_run"}
        try:
            chunk_rebuild.rollback(run, copy_files_into)
        except runs.RebuildConflictError as e:
            return {"status": "refused", "reason": str(e)}
    return {"status": "rolled_back", "live": run.source_index}


@celery_app.task(name="search.chunk_index_maintain", priority=UtilityPriority.BACKGROUND)
def maintain_chunk_index_task() -> dict[str, Any]:
    """Hourly: migrate a legacy index, end an expired rollback window, re-drive a lost swap."""
    from app.services.search.chunk_index_migration import migrate_legacy_index

    with _structure_lock(_SWAP_LOCK_SECONDS, _SWAP_LOCK_WAIT_SECONDS) as acquired:
        if not acquired:
            return {"status": "skipped", "reason": "index_structure_lock_busy"}
        migrated = migrate_legacy_index()
        runs.restore_lease()
        run = runs.active_run()
        if run is None or run.kind == runs.RUN_KIND_TENANT_MOVE:
            # A tenant move is driven by ``tasks/tenant_move_task.py``.
            return {"status": "idle", "migrated": migrated}
        ends = run.retention_ends_at
        if run.state == RebuildState.SWAPPED.value and ends is not None and time.time() >= ends:
            chunk_rebuild.retire_previous(run)
            return {"status": "retired", "index": run.source_index}
    if run.state == RebuildState.BUILDING.value and (
        runs.done_batches(run.run_id) >= run.total_batches
    ):
        finalize_chunk_rebuild_task.delay(run.run_id)
        return {"status": "finalize_redispatched", "run_id": run.run_id}
    return {"status": run.state, "migrated": migrated}
