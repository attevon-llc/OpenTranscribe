"""Which engine a live session runs on, from what the engines report they can serve now.

Two sources, one shape (:class:`LiveCapacity`, one per engine):

* **One engine** (the default): ``AdminService.Capacity`` (``engine.proto``), read fresh through
  the existing client. The session is bound to the engine's host name on the compose network
  (the host of ``OT_ENGINE_URL``): it is the token's ``eng``, the engine's ``live.engine_name``,
  and the ``<engine>`` of ``/engine/<engine>/v1/live``, which nginx resolves as a host name.
  ``CapacityResponse.engine_id`` is a per-process uuid and routes nowhere.
* **A fleet** (``OT_ENGINE_FLEET``, one engine per card): the engines' records in the fleet
  registry (``engine_client.fleet``), which carry the same capacity (the engine builds the record
  from ``AdminService.Capacity`` itself) and the engine's ``live.engine_name`` as ``live_name``.
  Only ready engines that are not draining count. An unreadable or empty registry falls back to
  the one engine at ``OT_ENGINE_URL``, as batch dispatch does.

``live_slots_free`` is the free live slots of an engine, one count shared by every kind (the proto
has no per-kind count). A kind is OFFERED by an engine that advertises the feature
``live.<kind>``: an engine advertises only kinds whose weights are installed and, for a gated
model, whose licence is accepted, so the API never offers one the engine would refuse to load.

The registry is up to a few seconds old, so a slot it shows free can be gone by the time the
browser connects: the engine reserves the slot at connect and answers ``busy`` when it is full
(live routing option A), and the browser asks for a new session.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from app.engine_client.client import engine_target
from app.engine_client.client import get_client
from app.engine_client.dispatch import eligible
from app.engine_client.errors import EngineError
from app.engine_client.fleet import EngineRecord
from app.engine_client.fleet import RegistryUnavailableError
from app.engine_client.fleet import fleet_enabled
from app.engine_client.fleet import registry
from app.engine_client.http_auth import EngineSecretError
from app.models.live_session import ENGINES
from app.services.live.errors import EngineNotOfferedError
from app.services.live.errors import NoFreeSlotError

FEATURE_PREFIX = "live."
#: Lowest latency first: what ``auto`` picks when the operator named no default.
PREFERENCE: tuple[str, ...] = ENGINES
RETRY_AFTER_S = 5


@dataclass(frozen=True)
class LiveCapacity:
    """What one engine can take right now."""

    engine_id: str
    slots_free: int
    #: Offered kinds, in :data:`PREFERENCE` order.
    offered: tuple[str, ...]


def engine_name() -> str:
    """The engine's routable name: the host of the engine this API calls."""
    return engine_target().rsplit(":", 1)[0]


def _offered(features: Iterable[str]) -> tuple[str, ...]:
    advertised = {f.removeprefix(FEATURE_PREFIX) for f in features if f.startswith(FEATURE_PREFIX)}
    return tuple(kind for kind in PREFERENCE if kind in advertised)


def _single_engine() -> LiveCapacity:
    """Ask the engine at ``OT_ENGINE_URL``.

    Raises:
        NoFreeSlotError: The engine cannot be asked (unreachable, secret missing, other major).
    """
    try:
        reply = get_client().capacity_reply()
    except (EngineError, EngineSecretError) as exc:
        raise NoFreeSlotError(
            "The transcription engine is not available.", retry_after_s=RETRY_AFTER_S
        ) from exc
    return LiveCapacity(
        engine_id=engine_name(),
        slots_free=int(reply.live_slots_free),
        offered=_offered(reply.features),
    )


def _from_record(record: EngineRecord) -> LiveCapacity:
    return LiveCapacity(
        engine_id=record.live_name,
        slots_free=record.live_slots_free,
        offered=_offered(record.features),
    )


def _fleet() -> tuple[LiveCapacity, ...] | None:
    """The fleet's usable engines; ``None`` when the registry is unreadable or holds no engine."""
    try:
        records = registry().records()
    except RegistryUnavailableError:
        return None
    if not records:
        return None
    return tuple(_from_record(r) for r in records if r.live_name and eligible(r))


def read_live_capacities() -> tuple[LiveCapacity, ...]:
    """Every engine a live session could go to, with what it can take now.

    Raises:
        NoFreeSlotError: The one engine cannot be asked.
    """
    if fleet_enabled():
        engines = _fleet()
        if engines is not None:
            return engines
    return (_single_engine(),)


def capacity_of(engine_id: str) -> LiveCapacity | None:
    """What the engine named ``engine_id`` can take now; ``None`` when it is not usable any more.

    Raises:
        NoFreeSlotError: The one engine cannot be asked.
    """
    return next((e for e in read_live_capacities() if e.engine_id == engine_id), None)


def _merged(engines: Iterable[LiveCapacity]) -> LiveCapacity:
    """One view of several engines: the slots summed, the kinds of any of them."""
    pool = tuple(engines)
    kinds = {kind for e in pool for kind in e.offered}
    return LiveCapacity(
        engine_id="",
        slots_free=sum(e.slots_free for e in pool),
        offered=tuple(kind for kind in PREFERENCE if kind in kinds),
    )


def free_by_kind(engines: Iterable[LiveCapacity]) -> dict[str, int]:
    """Free live slots per kind: the slots of every engine that offers it."""
    pool = tuple(engines)
    return {kind: sum(e.slots_free for e in pool if kind in e.offered) for kind in PREFERENCE}


def choose_engine(requested: str, default: str, capacity: LiveCapacity) -> str:
    """The kind a session runs on.

    Args:
        requested: ``auto`` or a kind, from the request.
        default: ``live.default_engine``: ``auto`` or a kind; used when ``requested`` is ``auto``.
        capacity: What the engine reported.

    Raises:
        EngineNotOfferedError: A named kind is not offered.
        NoFreeSlotError: Nothing is offered, or no slot is free.
    """
    if requested != "auto" and requested not in capacity.offered:
        raise EngineNotOfferedError(f"The engine '{requested}' is not available here.")
    if not capacity.offered or capacity.slots_free < 1:
        raise NoFreeSlotError(
            "No live transcription slot is free. Try again shortly.",
            retry_after_s=RETRY_AFTER_S,
        )
    if requested != "auto":
        return requested
    if default in capacity.offered:
        return default
    return capacity.offered[0]


def place(requested: str, default: str) -> tuple[LiveCapacity, str]:
    """The engine and the kind a new session runs on.

    The kind is chosen among the engines with a free slot (:func:`choose_engine`); the engine is
    the one offering that kind with the most free slots, then the first by name.

    Args:
        requested: ``auto`` or a kind, from the request.
        default: ``live.default_engine``.

    Raises:
        EngineNotOfferedError: A named kind is offered by no engine.
        NoFreeSlotError: No engine offering a usable kind has a free slot, or the one engine
            cannot be asked.
    """
    engines = read_live_capacities()
    if requested != "auto" and requested not in _merged(engines).offered:
        raise EngineNotOfferedError(f"The engine '{requested}' is not available here.")
    with_room = tuple(e for e in engines if e.slots_free >= 1)
    room = _merged(with_room)
    if requested != "auto" and requested not in room.offered:
        raise NoFreeSlotError(
            "No live transcription slot is free. Try again shortly.",
            retry_after_s=RETRY_AFTER_S,
        )
    kind = choose_engine(requested, default, room)
    best = min(
        (e for e in with_room if kind in e.offered),
        key=lambda e: (-e.slots_free, e.engine_id),
    )
    return best, kind
