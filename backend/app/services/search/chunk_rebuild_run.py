"""The run record and dirty set of a chunk-index rebuild (#1232 Lane A, plan section 3.2).

One rebuild at a time. ``chunks_rebuild:active`` names the run while it is building, swapping,
or inside its rollback retention window; the run itself is a Redis hash. Every bulk write of
the chunk plane adds its file uuids to the run's dirty set while a run is active
(``indexing/bulk.py``): ordinary writes land only in the live write index, so the rebuild
re-copies those files before it swaps (catch-up), and a rollback re-copies the files written
after the swap back into the retained index.

The run lives in Redis only. Owner decision D7 recommends a Postgres run table so a run
survives a Redis flush; that needs an Alembic revision and is left to a follow-up. Losing the
record loses only the bookkeeping: both indices and both aliases stay as they were, and
``GET /search/rebuild`` reports the topology read from the cluster.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict
from dataclasses import dataclass
from dataclasses import field
from enum import StrEnum
from typing import Any

from redis.exceptions import RedisError

from app.core.config import settings
from app.core.exceptions import SearchIndexError
from app.core.redis import get_redis
from app.services.embeddings.types import PROVIDER_OPENSEARCH
from app.services.embeddings.types import EmbeddingSpec
from app.services.search.chunk_index_topology import ChunkIndexTarget
from app.services.search.chunk_index_topology import spec_from_meta
from app.services.search.chunk_index_topology import spec_to_meta

logger = logging.getLogger(__name__)

ACTIVE_KEY = "chunks_rebuild:active"
_RUN_PREFIX = "chunks_rebuild:run:"
_DIRTY_PREFIX = "chunks_rebuild:dirty:"
_FAILED_PREFIX = "chunks_rebuild:failed:"
_DONE_PREFIX = "chunks_rebuild:done:"

#: A run record outlives its retention window by a week, so a finished run can be inspected.
_RECORD_GRACE_SECONDS = 7 * 86400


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
        total_batches: Build batches dispatched (finished ones: :func:`done_batches`).
        error: A fixed sentence when the run failed.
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
    total_batches: int = 0
    error: str | None = None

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


def _run_key(run_id: str) -> str:
    return f"{_RUN_PREFIX}{run_id}"


def _ttl() -> int:
    return int(settings.SEARCH_INDEX_ROLLBACK_RETENTION_HOURS * 3600) + _RECORD_GRACE_SECONDS


def save_run(run: RebuildRun) -> None:
    """Write the whole record."""
    data = asdict(run)
    data["spec"] = spec_to_meta(run.spec)
    get_redis().set(_run_key(run.run_id), json.dumps(data), ex=_ttl())


def load_run(run_id: str) -> RebuildRun | None:
    """Read a record, or ``None`` when it has expired or never existed."""
    raw = get_redis().get(_run_key(run_id))
    if not raw:
        return None
    data = json.loads(raw)
    spec = spec_from_meta({"embedding": data.pop("spec")})
    if spec is None:
        logger.error("Rebuild run %s has an unreadable spec", run_id)
        return None
    return RebuildRun(spec=spec, **data)


def claim_active(run_id: str) -> bool:
    """Take the one-rebuild-at-a-time slot; False when another run holds it."""
    return bool(get_redis().set(ACTIVE_KEY, run_id, nx=True, ex=_ttl()))


def active_run_id() -> str | None:
    """The run holding the slot."""
    raw = get_redis().get(ACTIVE_KEY)
    if raw is None:
        return None
    return raw.decode() if isinstance(raw, bytes) else str(raw)


def active_run() -> RebuildRun | None:
    """The run holding the slot, if its record is readable."""
    run_id = active_run_id()
    return load_run(run_id) if run_id else None


def release_active(run_id: str) -> None:
    """Free the slot and drop the run's dirty and failed sets, if ``run_id`` still holds it."""
    redis = get_redis()
    if active_run_id() == run_id:
        redis.delete(ACTIVE_KEY)
    redis.delete(f"{_DIRTY_PREFIX}{run_id}", f"{_FAILED_PREFIX}{run_id}", f"{_DONE_PREFIX}{run_id}")


def set_state(run: RebuildRun, state: RebuildState, *, error: str | None = None) -> None:
    """Move ``run`` to ``state`` and persist it."""
    run.state = state.value
    if error is not None:
        run.error = error
    if state == RebuildState.SWAPPED:
        run.swapped_at = time.time()
    save_run(run)
    logger.info("Chunk rebuild %s -> %s", run.run_id, state.value)


def count_batch_done(run_id: str) -> int:
    """Count one finished build batch atomically (batches finish concurrently)."""
    redis = get_redis()
    key = f"{_DONE_PREFIX}{run_id}"
    value = int(redis.incr(key))
    redis.expire(key, _ttl())
    return value


def done_batches(run_id: str) -> int:
    """How many build batches have finished."""
    return int(get_redis().get(f"{_DONE_PREFIX}{run_id}") or 0)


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
    redis = get_redis()
    key = f"{_DIRTY_PREFIX}{run_id}"
    redis.sadd(key, *sorted(file_uuids))
    redis.expire(key, _ttl())


def pop_dirty(run_id: str, count: int = 100) -> list[str]:
    """Take up to ``count`` dirty files (they are re-copied by the caller)."""
    popped = get_redis().spop(f"{_DIRTY_PREFIX}{run_id}", count)
    values: list[bytes | str] = (
        list(popped) if isinstance(popped, list | set) else [] if popped is None else [popped]
    )
    return sorted(v.decode() if isinstance(v, bytes) else str(v) for v in values)


def dirty_count(run_id: str) -> int:
    """How many files wait for catch-up."""
    return int(get_redis().scard(f"{_DIRTY_PREFIX}{run_id}") or 0)


def record_failed(run_id: str, file_uuids: list[str]) -> None:
    """Files a build batch could not copy; the catch-up retries them."""
    if not file_uuids:
        return
    redis = get_redis()
    key = f"{_FAILED_PREFIX}{run_id}"
    redis.sadd(key, *file_uuids)
    redis.expire(key, _ttl())


def requeue_failed(run_id: str) -> int:
    """Move failed files into the dirty set so the catch-up copies them again."""
    redis = get_redis()
    failed = redis.smembers(f"{_FAILED_PREFIX}{run_id}") or set()
    if not failed:
        return 0
    redis.sadd(f"{_DIRTY_PREFIX}{run_id}", *failed)
    redis.delete(f"{_FAILED_PREFIX}{run_id}")
    return len(failed)
