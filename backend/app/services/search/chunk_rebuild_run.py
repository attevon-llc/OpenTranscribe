"""The run record and dirty set of a chunk-index rebuild (#1232 Lane A, plan section 3.2).

One rebuild at a time. The RECORD is durable: ``search_index_run`` (v475, owner D7), whose
partial unique index admits one active run (building, swapping, or inside its rollback window),
so a Redis restart loses neither the history nor a resumable run. Redis holds only the live
state: the lease ``chunks_rebuild:active`` (read by every bulk write, re-taken from Postgres
hourly by ``restore_lease``), the per-run dirty and failed sets, and the batch counter.

Every bulk write of the chunk plane adds its file uuids to the run's dirty set while a run is
active (``indexing/bulk.py``): ordinary writes land only in the live write index, so the rebuild
re-copies those files before it swaps (catch-up), and a rollback re-copies the files written
after the swap back into the retained index. Lost Redis sets are covered by the catch-up's
index sweep and the verify step (``chunk_rebuild.py``).
"""

from __future__ import annotations

import datetime
import logging
import time
import uuid as uuid_pkg
from dataclasses import asdict
from dataclasses import dataclass
from dataclasses import field
from enum import StrEnum
from typing import Any
from typing import Protocol

from redis.exceptions import RedisError

from app.core.config import settings
from app.core.exceptions import SearchIndexError
from app.core.redis import get_request_redis
from app.db.session_utils import session_scope
from app.services.embeddings.types import PROVIDER_OPENSEARCH
from app.services.embeddings.types import EmbeddingSpec
from app.services.search.chunk_index_topology import ChunkIndexTarget
from app.services.search.chunk_index_topology import spec_from_meta
from app.services.search.chunk_index_topology import spec_to_meta

from . import rebuild_run_queries as queries

logger = logging.getLogger(__name__)

ACTIVE_KEY = "chunks_rebuild:active"
_DIRTY_PREFIX = "chunks_rebuild:dirty:"
_FAILED_PREFIX = "chunks_rebuild:failed:"
_DONE_PREFIX = "chunks_rebuild:done:"

#: The lease outlives the retention window by a day; ``restore_lease`` re-takes it hourly.
_LEASE_GRACE_SECONDS = 86400


#: The two strategies of a chunk-index rebuild, stored as ``search_index_run.kind``.
RUN_KIND_REBUILD = "rebuild"
RUN_KIND_COPY = "copy"


class RebuildState(StrEnum):
    """Where a run is. Only the first three hold ``ACTIVE_KEY``."""

    BUILDING = "building"
    SWAPPING = "swapping"
    SWAPPED = "swapped"
    FAILED = "failed"
    CANCELLED = "cancelled"
    ROLLED_BACK = "rolled_back"
    RETIRED = "retired"


ACTIVE_STATES = frozenset({RebuildState.BUILDING, RebuildState.SWAPPING, RebuildState.SWAPPED})


class RebuildConflictError(SearchIndexError):
    """The request conflicts with the run in progress (HTTP 409). ``str()`` is a fixed sentence."""


@dataclass
class RebuildRun:
    """One rebuild.

    Attributes:
        run_id: Opaque id (also the batches' lease token).
        state: :class:`RebuildState` value.
        source_index: The live index when the run started (retained after the swap).
        target_index: The index being built.
        model_name: Catalog name of the target model.
        previous_model_name: Catalog name of the source model (what a rollback restores).
        spec: The target ``EmbeddingSpec``.
        ml_model_id: ML Commons id of the target model (``opensearch`` provider).
        previous_ml_model_id: ML Commons id of the source model (``opensearch`` provider).
        build_pipeline: Ingest pipeline the build names (``opensearch`` provider).
        triggered_by: Admin user id.
        started_at: Epoch seconds.
        swapped_at: Epoch seconds, once swapped.
        finished_at: Epoch seconds, once the run reached a terminal state.
        total_batches: Build batches dispatched (finished ones: :func:`done_batches`).
        error: A fixed sentence when the run failed.
        kind: ``rebuild`` (re-embed from Postgres) or ``copy`` (``_reindex`` keeping the
            vectors; ``copy_rebuild.py``). Stored in ``search_index_run.kind``.
    """

    run_id: str
    state: str
    source_index: str
    target_index: str
    model_name: str
    previous_model_name: str
    spec: EmbeddingSpec
    ml_model_id: str | None
    previous_ml_model_id: str | None
    build_pipeline: str | None
    triggered_by: int | None
    started_at: float = field(default_factory=time.time)
    swapped_at: float | None = None
    finished_at: float | None = None
    total_batches: int = 0
    error: str | None = None
    kind: str = RUN_KIND_REBUILD

    def target(self) -> ChunkIndexTarget:
        """Where the build writes, and in which vector space."""
        return ChunkIndexTarget(
            index=self.target_index,
            spec=self.spec,
            ingest_pipeline=self.build_pipeline,
            provenance=provenance_label(self.model_name, self.spec),
        )

    @property
    def retention_ends_at(self) -> float | None:
        """When the retained source index may be deleted."""
        if self.swapped_at is None:
            return None
        return self.swapped_at + settings.SEARCH_INDEX_ROLLBACK_RETENTION_HOURS * 3600

    def to_public(self) -> dict[str, Any]:
        """A JSON-safe view for the admin API."""
        data = asdict(self)
        data["spec"] = spec_to_meta(self.spec)
        data["retention_ends_at"] = self.retention_ends_at
        data["dirty_files"] = dirty_count(self.run_id)
        data["done_batches"] = done_batches(self.run_id)
        return data


def provenance_label(model_name: str, spec: EmbeddingSpec) -> str:
    """The ``embedding_model`` stamp for documents in ``spec``'s space (#437 conventions).

    Pipeline-embedded documents carry the catalog name; an app provider stamps its spec's
    model, exactly as the live write path does (``indexing/vectors.app_index_embedding``).
    """
    return model_name if spec.provider == PROVIDER_OPENSEARCH else spec.model


def _ttl() -> int:
    return int(settings.SEARCH_INDEX_ROLLBACK_RETENTION_HOURS * 3600) + _LEASE_GRACE_SECONDS


def _epoch(value: datetime.datetime | None) -> float | None:
    return value.timestamp() if value is not None else None


def _stamp(value: float | None) -> datetime.datetime | None:
    return datetime.datetime.fromtimestamp(value, datetime.UTC) if value is not None else None


class RunStore(Protocol):
    """Where run records live: :class:`PostgresRunStore`, or a test's in-memory twin."""

    def insert(self, run: RebuildRun) -> bool: ...
    def get(self, run_id: str) -> RebuildRun | None: ...
    def active(self) -> RebuildRun | None: ...
    def recent(self, limit: int) -> list[RebuildRun]: ...
    def update(self, run: RebuildRun) -> None: ...


class PostgresRunStore:
    """The durable record (``search_index_run``, v475): one short session per call.

    The only path to ``rebuild_run_queries``; tests swap :data:`store` for an in-memory twin.
    """

    def insert(self, run: RebuildRun) -> bool:
        """Insert; False when another run already holds the one-active slot."""
        from sqlalchemy.exc import IntegrityError

        try:
            with session_scope() as db:
                queries.insert_run(db, **_row_values(run))
        except IntegrityError as exc:
            if "uq_search_index_run_one_active" in str(exc):
                return False
            raise
        return True

    def get(self, run_id: str) -> RebuildRun | None:
        with session_scope() as db:
            row = queries.get_run(db, uuid_pkg.UUID(run_id))
            return _from_row(row) if row is not None else None

    def active(self) -> RebuildRun | None:
        with session_scope() as db:
            row = queries.active_run(db)
            return _from_row(row) if row is not None else None

    def recent(self, limit: int) -> list[RebuildRun]:
        """The newest ``limit`` runs (history for the status endpoint)."""
        with session_scope() as db:
            rows = queries.list_runs(db, before=None, limit=limit)
            return [r for r in (_from_row(row) for row in rows) if r is not None]

    def update(self, run: RebuildRun) -> None:
        with session_scope() as db:
            queries.update_run(
                db,
                uuid_pkg.UUID(run.run_id),
                state=run.state,
                build_pipeline=run.build_pipeline,
                total_batches=run.total_batches,
                error=run.error,
                swapped_at=_stamp(run.swapped_at),
                finished_at=_stamp(run.finished_at),
            )


def _row_values(run: RebuildRun) -> dict[str, Any]:
    return {
        "uuid": uuid_pkg.UUID(run.run_id),
        "kind": run.kind,
        "state": run.state,
        "source_index": run.source_index,
        "target_index": run.target_index,
        "model_name": run.model_name,
        "previous_model_name": run.previous_model_name,
        "spec": spec_to_meta(run.spec),
        "ml_model_id": run.ml_model_id,
        "previous_ml_model_id": run.previous_ml_model_id,
        "build_pipeline": run.build_pipeline,
        "triggered_by": run.triggered_by,
        "total_batches": run.total_batches,
        "error": run.error,
        "created_at": _stamp(run.started_at),
    }


def _from_row(row: Any) -> RebuildRun | None:
    """Plain data out of an ORM row (it never leaves the session)."""
    spec = spec_from_meta({"embedding": row.spec})
    if spec is None:
        logger.error("Rebuild run %s has an unreadable spec", row.uuid)
        return None
    return RebuildRun(
        run_id=str(row.uuid),
        state=row.state,
        source_index=row.source_index,
        target_index=row.target_index,
        model_name=row.model_name,
        previous_model_name=row.previous_model_name,
        spec=spec,
        ml_model_id=row.ml_model_id,
        previous_ml_model_id=row.previous_ml_model_id,
        build_pipeline=row.build_pipeline,
        triggered_by=row.triggered_by,
        started_at=_epoch(row.created_at) or time.time(),
        swapped_at=_epoch(row.swapped_at),
        finished_at=_epoch(row.finished_at),
        total_batches=int(row.total_batches),
        error=row.error,
        kind=row.kind,
    )


#: The record store. Module-level so tests can swap in an in-memory twin.
store: RunStore = PostgresRunStore()


def recent_runs(limit: int = 10) -> list[RebuildRun]:
    """The newest runs, any state (bounded)."""
    return store.recent(min(max(limit, 1), 50))


def save_run(run: RebuildRun) -> None:
    """Persist the mutable fields of ``run``."""
    store.update(run)


def load_run(run_id: str) -> RebuildRun | None:
    """One run by id (its public uuid), or ``None``."""
    return store.get(run_id)


def create_run(run: RebuildRun) -> bool:
    """Record a new run and take the live lease. False when another run is active."""
    if not store.insert(run):
        return False
    get_request_redis().set(ACTIVE_KEY, run.run_id, ex=_ttl())
    return True


def active_run_id() -> str | None:
    """The live lease (Redis): the hot path of every bulk write reads it."""
    raw = get_request_redis().get(ACTIVE_KEY)
    if raw is None:
        return None
    return raw.decode() if isinstance(raw, bytes) else str(raw)


def active_run() -> RebuildRun | None:
    """The active run, from the durable record (survives a Redis restart)."""
    return store.active()


def restore_lease() -> str | None:
    """Re-take the live lease from the durable record after a Redis restart (hourly)."""
    run = store.active()
    if run is None:
        if active_run_id() is not None:
            get_request_redis().delete(ACTIVE_KEY)  # a lease left by a run that has since ended
        return None
    if active_run_id() != run.run_id:
        get_request_redis().set(ACTIVE_KEY, run.run_id, ex=_ttl())
        logger.warning("Restored the rebuild lease of run %s from Postgres", run.run_id)
    return run.run_id


def release_active(run_id: str) -> None:
    """Drop the live lease and the run's Redis sets, if ``run_id`` still holds the lease."""
    redis = get_request_redis()
    if active_run_id() == run_id:
        redis.delete(ACTIVE_KEY)
    redis.delete(f"{_DIRTY_PREFIX}{run_id}", f"{_FAILED_PREFIX}{run_id}", f"{_DONE_PREFIX}{run_id}")


def set_state(run: RebuildRun, state: RebuildState, *, error: str | None = None) -> None:
    """Move ``run`` to ``state`` and persist it; a terminal state stamps ``finished_at``."""
    run.state = state.value
    if error is not None:
        run.error = error
    if state == RebuildState.SWAPPED:
        run.swapped_at = time.time()
    if state not in ACTIVE_STATES:
        run.finished_at = time.time()
    save_run(run)
    logger.info("Chunk rebuild %s -> %s", run.run_id, state.value)


def count_batch_done(run_id: str) -> int:
    """Count one finished build batch atomically (batches finish concurrently)."""
    redis = get_request_redis()
    key = f"{_DONE_PREFIX}{run_id}"
    value = int(redis.incr(key))
    redis.expire(key, _ttl())
    return value


def done_batches(run_id: str) -> int:
    """How many build batches have finished."""
    return int(get_request_redis().get(f"{_DONE_PREFIX}{run_id}") or 0)


# --------------------------------------------------------------------------------------
# Dirty and failed files
# --------------------------------------------------------------------------------------


def mark_dirty(file_uuids: set[str]) -> None:
    """Record files an ordinary write is about to change while a run is active.

    One Redis ``GET`` per bulk write when no run is active. A Redis error is logged and the
    write proceeds: every run step keeps its state in Redis too, so a rebuild cannot advance
    while Redis is down, and the swap's catch-up also re-copies every file the live index
    shows as written since the run started (``chunk_rebuild.files_written_since``).
    """
    if not file_uuids:
        return
    try:
        run_id = active_run_id()
    except RedisError as exc:
        logger.error(
            "Could not read the rebuild slot; %d file(s) not marked: %s", len(file_uuids), exc
        )
        return
    if run_id is None:
        return
    mark_files_dirty(run_id, file_uuids)


def mark_files_dirty(run_id: str, file_uuids: set[str]) -> None:
    """Add files to ``run_id``'s dirty set directly (the catch-up's index sweep)."""
    if not file_uuids:
        return
    redis = get_request_redis()
    key = f"{_DIRTY_PREFIX}{run_id}"
    redis.sadd(key, *sorted(file_uuids))
    redis.expire(key, _ttl())


def pop_dirty(run_id: str, count: int = 100) -> list[str]:
    """Take up to ``count`` dirty files (they are re-copied by the caller)."""
    popped = get_request_redis().spop(f"{_DIRTY_PREFIX}{run_id}", count)
    values: list[bytes | str] = (
        list(popped) if isinstance(popped, list | set) else [] if popped is None else [popped]
    )
    return sorted(v.decode() if isinstance(v, bytes) else str(v) for v in values)


def dirty_count(run_id: str) -> int:
    """How many files wait for catch-up."""
    return int(get_request_redis().scard(f"{_DIRTY_PREFIX}{run_id}") or 0)


def record_failed(run_id: str, file_uuids: list[str]) -> None:
    """Files a build batch could not copy; the catch-up retries them."""
    if not file_uuids:
        return
    redis = get_request_redis()
    key = f"{_FAILED_PREFIX}{run_id}"
    redis.sadd(key, *file_uuids)
    redis.expire(key, _ttl())


def requeue_failed(run_id: str) -> int:
    """Move failed files into the dirty set so the catch-up copies them again."""
    redis = get_request_redis()
    failed = redis.smembers(f"{_FAILED_PREFIX}{run_id}") or set()
    if not failed:
        return 0
    redis.sadd(f"{_DIRTY_PREFIX}{run_id}", *failed)
    redis.delete(f"{_FAILED_PREFIX}{run_id}")
    return len(failed)
