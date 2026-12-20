"""The engine fleet registry, as the API and the workers read it.

A deployment that runs several engines (one per card: ``deploy/compose/docker-compose.engine-scale.yml``) sets
``OT_ENGINE_FLEET=true`` on the backend and the workers, and each engine writes its record to
Redis as ``engine:<engine id>`` with a TTL heartbeat (``fleet.advertise_url`` in the engine
config; ``ot-engine-server/src/registry_record.rs`` writes it, record version 2). Without the
switch nothing here runs and every call goes to the one engine at ``OT_ENGINE_URL``: the
single-engine default does not touch the registry at all.

* **Reading.** ``SCAN MATCH engine:*`` then one ``MGET``
  (https://redis.io/docs/latest/commands/scan/, https://redis.io/docs/latest/commands/mget/):
  two round trips for the whole fleet, never one per engine, cached in-process for
  ``SNAPSHOT_TTL_S``. A record expires on its own when its engine stops beating, so the reader
  needs no reaper. The client is ``core.redis.get_request_redis`` (bounded socket timeouts).
* **Versions.** A record of another version or a malformed one is skipped and logged; a restart
  that left its old record behind is folded away by keeping the newest heartbeat per gRPC target.
* **Redis down.** ``RegistryUnavailableError``: the dispatcher then falls back to
  ``OT_ENGINE_URL``, the engine every deployment runs, so a Redis outage degrades routing to one
  engine instead of failing every call.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from typing import Any
from typing import Final

from google.protobuf.descriptor import FieldDescriptor

from app.core.env import env_bool
from app.engine_client._gen import engine_pb2 as pb

logger = logging.getLogger(__name__)

#: The engine writes ``engine:<engine id>`` (``registry_record::KEY_PREFIX``).
KEY_PREFIX: Final = "engine:"
#: The record layout this reader understands (``registry_record::RECORD_VERSION``).
RECORD_VERSION: Final = 2
#: How long one registry read is trusted: under the engine's refresh period (a third of its TTL).
SNAPSHOT_TTL_S: Final = 2.0
#: ``SCAN``'s per-call hint; the fleet is a handful of engines, the bound below a hard stop.
SCAN_COUNT: Final = 100
MAX_ENGINES: Final = 256
#: Integer field types of ``ForgetResponse``: every one is a count, summed over engines.
_COUNT_TYPES: Final = frozenset(
    {
        FieldDescriptor.TYPE_UINT32,
        FieldDescriptor.TYPE_UINT64,
        FieldDescriptor.TYPE_INT32,
        FieldDescriptor.TYPE_INT64,
    }
)


class RegistryUnavailableError(RuntimeError):
    """The registry could not be read (Redis unreachable or answering errors)."""


@dataclass(frozen=True)
class EngineGpu:
    """The card an engine runs on, as it reports it; ``None`` means the board does not report it."""

    name: str
    uuid: str
    index: int | None
    memory_total_bytes: int | None
    memory_used_bytes: int | None
    utilization_percent: int | None
    temperature_c: int | None


@dataclass(frozen=True)
class EngineRecord:
    """One engine as its registry record describes it."""

    engine_id: str
    address: str
    grpc: str
    live_name: str
    family: str
    profile: str
    config_sha256: str
    ready: bool
    draining: bool
    features: frozenset[str]
    loaded_models: frozenset[str]
    free_audio_seconds: float
    inflight_audio_seconds: float
    queue_depth: Mapping[str, int] = field(default_factory=dict)
    live_slots_free: int = 0
    #: Free live slots of each kind; empty when the engine reports none (the shared count stands).
    live_slots_free_by_kind: Mapping[str, int] = field(default_factory=dict)
    heartbeat_unix_ms: int = 0
    #: ``None`` for a CPU engine, an older engine, or a ``gpu`` object that did not parse.
    gpu: EngineGpu | None = None

    @property
    def state(self) -> str:
        """``draining``, ``ready`` or ``not_ready``: the label of ``ot_dispatch_engines``."""
        if self.draining:
            return "draining"
        return "ready" if self.ready else "not_ready"

    @property
    def queued(self) -> int:
        """Queued jobs over every admission class."""
        return sum(self.queue_depth.values())


def fleet_enabled() -> bool:
    """Whether this deployment routes across a fleet (``OT_ENGINE_FLEET``)."""
    return env_bool("OT_ENGINE_FLEET", default=False)


def _opt_int(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise TypeError(f"not a number: {value!r}")
    return int(value)


def parse_gpu(raw: Any, engine_id: str) -> EngineGpu | None:
    """The record's ``gpu`` object, or ``None`` (logged) when absent or malformed.

    A malformed object drops only itself: the engine stays routable.
    """
    if raw is None:
        return None
    try:
        if not isinstance(raw, dict):
            raise TypeError("gpu is not an object")
        return EngineGpu(
            name=str(raw["name"]),
            uuid=str(raw["uuid"]),
            index=_opt_int(raw.get("index")),
            memory_total_bytes=_opt_int(raw.get("memory_total_bytes")),
            memory_used_bytes=_opt_int(raw.get("memory_used_bytes")),
            utilization_percent=_opt_int(raw.get("utilization_percent")),
            temperature_c=_opt_int(raw.get("temperature_c")),
        )
    except (ValueError, KeyError, TypeError) as exc:
        logger.warning("fleet record gpu dropped (engine %s): %s", engine_id, exc)
        return None


def parse_record(raw: bytes | str) -> EngineRecord | None:
    """A record, or ``None`` (logged) when it is malformed or of another version."""
    try:
        data: Any = json.loads(raw)
        version = data.get("version") if isinstance(data, dict) else None
        if version != RECORD_VERSION:
            logger.warning("fleet record skipped: version %r is not %d", version, RECORD_VERSION)
            return None
        return EngineRecord(
            engine_id=str(data["engine_id"]),
            address=str(data["address"]),
            grpc=str(data["grpc"]),
            live_name=str(data["live_name"]),
            family=str(data["family"]),
            profile=str(data["profile"]),
            config_sha256=str(data["config_sha256"]),
            ready=bool(data["ready"]),
            draining=bool(data["draining"]),
            features=frozenset(str(f) for f in data["features"]),
            loaded_models=frozenset(str(m) for m in data["loaded_models"]),
            free_audio_seconds=float(data["free_audio_seconds"]),
            inflight_audio_seconds=float(data["inflight_audio_seconds"]),
            queue_depth={str(k): int(v) for k, v in data["queue_depth"].items()},
            live_slots_free=int(data["live_slots_free"]),
            live_slots_free_by_kind={
                str(k): int(v) for k, v in data.get("live_slots_free_by_kind", {}).items()
            },
            heartbeat_unix_ms=int(data["heartbeat_unix_ms"]),
            gpu=parse_gpu(data.get("gpu"), str(data["engine_id"])),
        )
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        logger.warning("fleet record skipped: %s", exc)
        return None


def read_registry(redis: Any) -> tuple[EngineRecord, ...]:
    """Every live record, newest heartbeat per gRPC target, sorted by engine id.

    Raises:
        RegistryUnavailableError: Redis could not be read.
    """
    import redis as redis_lib

    try:
        keys = []
        for key in redis.scan_iter(match=f"{KEY_PREFIX}*", count=SCAN_COUNT):
            keys.append(key)
            if len(keys) >= MAX_ENGINES:
                logger.warning("fleet registry holds over %d engines; reading those", MAX_ENGINES)
                break
        values = redis.mget(keys) if keys else []
    except redis_lib.RedisError as exc:
        raise RegistryUnavailableError(str(exc)) from exc
    newest: dict[str, EngineRecord] = {}
    for raw in values:
        if raw is None:  # expired between SCAN and MGET
            continue
        record = parse_record(raw)
        if record is None:
            continue
        held = newest.get(record.grpc)
        if held is None or record.heartbeat_unix_ms > held.heartbeat_unix_ms:
            newest[record.grpc] = record
    return tuple(sorted(newest.values(), key=lambda r: r.engine_id))


class Registry:
    """A cached view of the registry, shared by the threads of one process."""

    def __init__(
        self,
        redis: Callable[[], Any],
        *,
        clock: Callable[[], float] = time.monotonic,
        ttl_s: float = SNAPSHOT_TTL_S,
    ) -> None:
        """A view reading through ``redis()`` at most once per ``ttl_s``."""
        self._redis = redis
        self._clock = clock
        self._ttl_s = ttl_s
        self._lock = threading.Lock()
        self._snapshot: tuple[float, tuple[EngineRecord, ...]] | None = None

    def records(self) -> tuple[EngineRecord, ...]:
        """The records, from a snapshot at most ``ttl_s`` old.

        Raises:
            RegistryUnavailableError: Redis could not be read (nothing is cached for a failure,
                so the next call tries again).
        """
        with self._lock:
            now = self._clock()
            if self._snapshot is not None and now - self._snapshot[0] < self._ttl_s:
                return self._snapshot[1]
            records = read_registry(self._redis())
            self._snapshot = (now, records)
            return records

    def invalidate(self) -> None:
        """Drop the snapshot: the next read goes to Redis."""
        with self._lock:
            self._snapshot = None


def _default_redis() -> Any:
    from app.core.redis import get_request_redis

    return get_request_redis()


_registry = Registry(_default_redis)


def registry() -> Registry:
    """The process's registry view."""
    return _registry


def merge_forget(replies: Iterable[pb.ForgetResponse]) -> pb.ForgetResponse:
    """One ``ForgetResponse`` summing every count field of ``replies`` (one per engine)."""
    merged = pb.ForgetResponse()
    for reply in replies:
        for fd, value in reply.ListFields():
            if fd.type in _COUNT_TYPES:
                setattr(merged, fd.name, getattr(merged, fd.name) + value)
    return merged
