"""Which engine a call goes to when the deployment runs a fleet (``fleet.py``).

gRPC's own client-side load balancing (``round_robin``, https://grpc.io/docs/guides/custom-load-balancing/
and https://github.com/grpc/grpc/blob/master/doc/load-balancing.md) spreads calls over the
addresses of ONE target and knows nothing of what each backend serves or how full it is. Routing
here needs both, from the registry records the engines publish:

* **Capability.** An engine is a candidate only if it is ready, not ``draining``, serves every
  feature the call needs and, when the call names one, has the model loaded.
* **Capacity.** Candidates are ordered by free audio-seconds (most first), then by queued jobs
  (fewest first), then by engine id, so the order is deterministic for a given registry.
* **Retry the next engine.** A call refused with ``RESOURCE_EXHAUSTED`` or ``UNAVAILABLE``
  marks its engine for the refusal's retry delay (``penalize``); the caller's own retry then
  lands on the next candidate. A marked engine is still used when it is the only one left.
* **Never draining.** A draining engine is never picked for new work; it is still a target for
  calls about work it already holds (``all_targets``: erasure).

No candidate (no registry entry, every engine draining or not ready, Redis unreachable) means
``None``: the client then calls ``OT_ENGINE_URL``, the engine every deployment runs.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Sequence
from typing import Final

from app.engine_client.fleet import EngineRecord
from app.engine_client.fleet import Registry
from app.engine_client.fleet import RegistryUnavailableError
from app.engine_client.fleet import registry

logger = logging.getLogger(__name__)

#: How long a refused engine is passed over when the refusal named no retry delay.
DEFAULT_PENALTY_S: Final = 2.0
#: Upper bound of one pass-over, whatever delay the engine named.
MAX_PENALTY_S: Final = 30.0


def eligible(record: EngineRecord, features: Iterable[str] = (), model: str | None = None) -> bool:
    """Whether ``record`` may take new work that needs ``features`` (and ``model``)."""
    if record.draining or not record.ready:
        return False
    if not set(features) <= record.features:
        return False
    return model is None or model in record.loaded_models


def order(
    records: Iterable[EngineRecord], *, features: Iterable[str] = (), model: str | None = None
) -> list[EngineRecord]:
    """The eligible records, best first (most free audio-seconds, fewest queued, engine id)."""
    wanted = tuple(features)
    usable = [r for r in records if eligible(r, wanted, model)]
    return sorted(usable, key=lambda r: (-r.free_audio_seconds, r.queued, r.engine_id))


class Dispatcher:
    """Picks an engine per call from the registry and remembers recent refusals."""

    def __init__(
        self,
        source: Callable[[], Registry] = registry,
        *,
        clock: Callable[[], float] = time.monotonic,
        observe: Callable[[float], None] | None = None,
    ) -> None:
        """A dispatcher over ``source()``'s records; ``observe`` gets each pick's seconds."""
        self._source = source
        self._clock = clock
        self._observe = observe
        self._lock = threading.Lock()
        self._passed_over: dict[str, float] = {}

    def penalize(self, target: str, retry_after_s: float | None) -> None:
        """Pass over ``target`` for ``retry_after_s`` (bounded): it just refused a call."""
        wait = min(retry_after_s or DEFAULT_PENALTY_S, MAX_PENALTY_S)
        with self._lock:
            self._passed_over[target] = self._clock() + wait

    def _records(self) -> Sequence[EngineRecord]:
        try:
            return self._source().records()
        except RegistryUnavailableError as exc:
            logger.warning("fleet registry unreadable (%s); calling OT_ENGINE_URL", exc)
            return ()

    def candidates(
        self, *, features: Iterable[str] = (), model: str | None = None
    ) -> list[EngineRecord]:
        """Eligible engines, best first, with engines passed over for a refusal moved last."""
        started = self._clock()
        ordered = order(self._records(), features=features, model=model)
        with self._lock:
            now = self._clock()
            self._passed_over = {t: u for t, u in self._passed_over.items() if u > now}
            passed = set(self._passed_over)
        result = [r for r in ordered if r.grpc not in passed]
        result += [r for r in ordered if r.grpc in passed]
        if self._observe is not None:
            self._observe(self._clock() - started)
        return result

    def pick_target(self, *, features: Iterable[str] = (), model: str | None = None) -> str | None:
        """The gRPC target of the best engine, or ``None`` when no engine is a candidate."""
        best = self.candidates(features=features, model=model)
        return best[0].grpc if best else None

    def all_targets(self) -> list[str]:
        """Every registered engine's target, draining or not ready included.

        Raises:
            RegistryUnavailableError: The registry could not be read, so the set of engines
                that may hold state is unknown.
        """
        return [r.grpc for r in self._source().records()]
