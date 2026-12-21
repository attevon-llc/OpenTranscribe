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

``live_slots_free_by_kind`` is the free live slots of each kind: a slot of one kind never serves
another, so a kind is admitted on its own count. An engine that predates the field (contract
below 1.4, or a registry record without it) sends none, and the shared ``live_slots_free`` stands
for every kind. A kind is OFFERED by an engine that advertises the feature ``live.<kind>``: an
engine advertises only kinds whose weights are installed and, for a gated model, whose licence is
accepted, so the API never offers one the engine would refuse to load.
``live.nvidia_streaming.multilingual`` beside it means the streaming engine serves the
multilingual model set (Nemotron 3.5 ASR Streaming) rather than the English one.

The registry is up to a few seconds old, so a slot it shows free can be gone by the time the
browser connects: the engine reserves the slot at connect and answers ``busy`` when it is full
(live routing option A), and the browser asks for a new session.
"""

from __future__ import annotations

from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field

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
MULTILINGUAL_STREAMING_FEATURE = "live.nvidia_streaming.multilingual"
#: Beside ``live.nvidia_streaming`` while the engine serves the English set, alone or with the
#: multilingual one (English sessions then run on the English model, the rest on the other).
ENGLISH_STREAMING_FEATURE = "live.nvidia_streaming.english"
#: Lowest latency first: what ``auto`` picks when the operator named no default.
PREFERENCE: tuple[str, ...] = ENGINES
RETRY_AFTER_S = 5


@dataclass(frozen=True)
class LiveCapacity:
    """What one engine can take right now."""

    engine_id: str
    #: Free slots over every kind.
    slots_free: int
    #: Offered kinds, in :data:`PREFERENCE` order.
    offered: tuple[str, ...]
    #: Free slots of each offered kind.
    free_by_kind: Mapping[str, int] = field(default_factory=dict)
    #: The streaming engine serves the multilingual model set.
    streaming_multilingual: bool = False
    #: The streaming engine serves the English model set (an engine that predates the feature and
    #: serves streaming without the multilingual set serves the English one).
    streaming_english: bool = False

    def free(self, kind: str) -> int:
        """Free slots of one kind; the shared count when the engine reports no per-kind one."""
        return (
            self.free_by_kind.get(kind, self.slots_free) if self.free_by_kind else self.slots_free
        )


def engine_name() -> str:
    """The engine's routable name: the host of the engine this API calls."""
    return engine_target().rsplit(":", 1)[0]


def _offered(features: Iterable[str]) -> tuple[str, ...]:
    advertised = {f.removeprefix(FEATURE_PREFIX) for f in features if f.startswith(FEATURE_PREFIX)}
    return tuple(kind for kind in PREFERENCE if kind in advertised)


def read_live_capacity() -> LiveCapacity:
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
        free_by_kind=dict(reply.live_slots_free_by_kind),
        streaming_multilingual=MULTILINGUAL_STREAMING_FEATURE in reply.features,
        streaming_english=ENGLISH_STREAMING_FEATURE in reply.features,
    )


def _from_record(record: EngineRecord) -> LiveCapacity:
    return LiveCapacity(
        engine_id=record.live_name,
        slots_free=record.live_slots_free,
        offered=_offered(record.features),
        free_by_kind=dict(record.live_slots_free_by_kind),
        streaming_multilingual=MULTILINGUAL_STREAMING_FEATURE in record.features,
        streaming_english=ENGLISH_STREAMING_FEATURE in record.features,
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
    return (read_live_capacity(),)


def capacity_of(engine_id: str) -> LiveCapacity | None:
    """What the engine named ``engine_id`` can take now; ``None`` when it is not usable any more.

    Raises:
        NoFreeSlotError: The one engine cannot be asked.
    """
    return next((e for e in read_live_capacities() if e.engine_id == engine_id), None)


def free_by_kind(engines: Iterable[LiveCapacity]) -> dict[str, int]:
    """Free live slots per kind: each engine that offers it counts its slots of that kind."""
    pool = tuple(engines)
    return {kind: sum(e.free(kind) for e in pool if kind in e.offered) for kind in PREFERENCE}


def merged(engines: Iterable[LiveCapacity]) -> LiveCapacity:
    """One view of several engines: the slots summed per kind, the kinds of any of them.

    The streaming engine counts as multilingual only when every engine that offers it is: a
    language the merged view lists must be one any of them can be placed on.
    """
    pool = tuple(engines)
    kinds = {kind for e in pool for kind in e.offered}
    streaming = [e for e in pool if "nvidia_streaming" in e.offered]
    return LiveCapacity(
        engine_id="",
        slots_free=sum(e.slots_free for e in pool),
        offered=tuple(kind for kind in PREFERENCE if kind in kinds),
        free_by_kind={k: n for k, n in free_by_kind(pool).items() if k in kinds},
        streaming_multilingual=bool(streaming) and all(e.streaming_multilingual for e in streaming),
    )


#: The live kind whose model is loaded only while it has room on the card: the engine reads its
#: free slots as 0 while the card's room is taken by work in flight.
STREAMING = "nvidia_streaming"
#: Where a streaming session runs when the streaming model has no room: re-decode on the offline
#: Whisper model the app chose, which the engine already holds for file transcription.
OFFLINE_FALLBACK = "whisper"

#: The kinds that can identify the language themselves: ``auto`` language resolves to Whisper
#: only in the engine's table (``ot-engine-live`` ``asr::resolve_auto``).
AUTO_LANGUAGE_KINDS: tuple[str, ...] = ("whisper",)


def choose_engine(
    requested: str,
    default: str,
    capacity: LiveCapacity,
    language: str,
    fallbacks: tuple[str, ...] = (OFFLINE_FALLBACK,),
) -> str:
    """The kind a session runs on.

    Args:
        requested: ``auto`` or a kind, from the request.
        default: ``live.default_engine``: ``auto`` or a kind; used when ``requested`` is ``auto``.
        capacity: What the engine reported.
        language: The session language, ``auto`` for "detect automatically".
        fallbacks: The kinds of the chosen offline models, in order: Parakeet then Whisper when
            the user's files run on Parakeet, Whisper alone otherwise.

    A streaming request (named, or the operator's default) whose slots read 0 (no free slot, or no
    room on the card for the model) runs on the first of ``fallbacks`` with a free slot instead
    (only Whisper when the language is left to be detected), so live captions work on a small
    card; the session's resolved engine says which one runs.

    Raises:
        EngineNotOfferedError: A named kind is not offered, or cannot serve the language.
        NoFreeSlotError: Nothing is offered, or no slot of the kind is free.
    """
    if requested != "auto":
        if requested not in capacity.offered:
            raise EngineNotOfferedError(f"The engine '{requested}' is not available here.")
        if language == "auto" and requested not in AUTO_LANGUAGE_KINDS:
            raise EngineNotOfferedError(
                f"The engine '{requested}' cannot detect the language by itself."
            )
    open_kinds = tuple(kind for kind in capacity.offered if capacity.free(kind) >= 1)
    fallback = next(
        (
            kind
            for kind in fallbacks
            if kind in open_kinds and (language != "auto" or kind in AUTO_LANGUAGE_KINDS)
        ),
        None,
    )
    if requested != "auto":
        if requested in open_kinds:
            return requested
        if requested == STREAMING and fallback:
            return fallback
        raise NoFreeSlotError(
            "No live transcription slot is free. Try again shortly.",
            retry_after_s=RETRY_AFTER_S,
        )
    if not open_kinds:
        raise NoFreeSlotError(
            "No live transcription slot is free. Try again shortly.",
            retry_after_s=RETRY_AFTER_S,
        )
    if default in open_kinds:
        return default
    if default == STREAMING and fallback:
        return fallback
    return open_kinds[0]


def place(
    requested: str,
    default: str,
    language: str,
    fallbacks: tuple[str, ...] = (OFFLINE_FALLBACK,),
) -> tuple[LiveCapacity, str]:
    """The engine and the kind a new session runs on.

    The kind is chosen over every engine's slots of each kind (:func:`choose_engine`); the engine
    is the one offering that kind with the most free slots of it, then the first by name.

    Args:
        requested: ``auto`` or a kind, from the request.
        default: ``live.default_engine``.
        language: The session language, ``auto`` for "detect automatically".
        fallbacks: The chosen offline models' kinds a streaming session without room runs on.

    Raises:
        EngineNotOfferedError: A named kind is offered by no engine, or cannot serve the language.
        NoFreeSlotError: No engine offering a usable kind has a free slot of it, or the one
            engine cannot be asked.
    """
    engines = read_live_capacities()
    kind = choose_engine(requested, default, merged(engines), language, fallbacks)
    best = min(
        (e for e in engines if kind in e.offered and e.free(kind) >= 1),
        key=lambda e: (-e.free(kind), e.engine_id),
    )
    return best, kind
