"""Which engine a live session runs on, from what the engine reports it can serve now.

Source of truth: ``AdminService.Capacity`` (``engine.proto``), read fresh through the existing client:

* The session is bound to the engine's host name on the compose network (the host of
  ``OT_ENGINE_URL``, the address this client already calls): it is the token's ``eng``, the
  engine's ``live.engine_name``, and the ``<engine>`` of ``/engine/<engine>/v1/live``, which nginx
  resolves as a host name. ``CapacityResponse.engine_id`` is a per-process uuid and routes nowhere.
* ``CapacityResponse.live_slots_free_by_kind`` is the free live slots of each kind: a slot of one
  kind never serves another, so a kind is admitted on its own count. An engine that predates the
  field (contract below 1.4) sends none, and the shared ``live_slots_free`` stands for every kind.
* An engine kind is OFFERED when the engine advertises the feature ``live.<kind>``: the engine
  advertises only kinds whose weights are installed and, for a gated model, whose licence is
  accepted, so the API never offers one the engine would refuse to load.
* ``live.nvidia_streaming.multilingual`` beside it means the streaming engine serves the
  multilingual model set (Nemotron 3.5 ASR Streaming) rather than the English one.

The plan's Redis registry record (``engine:{id}``) does not exist yet; when it does, this module
is the one place that changes.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field

from app.engine_client.client import engine_target
from app.engine_client.client import get_client
from app.engine_client.errors import EngineError
from app.engine_client.http_auth import EngineSecretError
from app.models.live_session import ENGINES
from app.services.live.errors import EngineNotOfferedError
from app.services.live.errors import NoFreeSlotError

FEATURE_PREFIX = "live."
MULTILINGUAL_STREAMING_FEATURE = "live.nvidia_streaming.multilingual"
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

    def free(self, kind: str) -> int:
        """Free slots of one kind; the shared count when the engine reports no per-kind one."""
        return (
            self.free_by_kind.get(kind, self.slots_free) if self.free_by_kind else self.slots_free
        )


def engine_name() -> str:
    """The engine's routable name: the host of the engine this API calls."""
    return engine_target().rsplit(":", 1)[0]


def read_live_capacity() -> LiveCapacity:
    """Ask the engine.

    Raises:
        NoFreeSlotError: The engine cannot be asked (unreachable, secret missing, other major).
    """
    try:
        reply = get_client().capacity_reply()
    except (EngineError, EngineSecretError) as exc:
        raise NoFreeSlotError(
            "The transcription engine is not available.", retry_after_s=RETRY_AFTER_S
        ) from exc
    advertised = {f.removeprefix(FEATURE_PREFIX) for f in reply.features if f.startswith("live.")}
    return LiveCapacity(
        engine_id=engine_name(),
        slots_free=int(reply.live_slots_free),
        offered=tuple(kind for kind in PREFERENCE if kind in advertised),
        free_by_kind=dict(reply.live_slots_free_by_kind),
        streaming_multilingual=MULTILINGUAL_STREAMING_FEATURE in reply.features,
    )


#: The kinds that can identify the language themselves: ``auto`` language resolves to Whisper
#: only in the engine's table (``ot-engine-live`` ``asr::resolve_auto``).
AUTO_LANGUAGE_KINDS: tuple[str, ...] = ("whisper",)


def choose_engine(requested: str, default: str, capacity: LiveCapacity, language: str) -> str:
    """The kind a session runs on.

    Args:
        requested: ``auto`` or a kind, from the request.
        default: ``live.default_engine``: ``auto`` or a kind; used when ``requested`` is ``auto``.
        capacity: What the engine reported.
        language: The session language, ``auto`` for "detect automatically".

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
    if requested != "auto":
        if requested in open_kinds:
            return requested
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
    return open_kinds[0]
