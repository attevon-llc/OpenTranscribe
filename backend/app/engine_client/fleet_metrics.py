"""The engine fleet on the API's ``/metrics``: engines by state, free live slots, backlog.

Refreshed at scrape time (``api/endpoints/metrics.py``) from the same registry the dispatcher
reads, and only when ``OT_ENGINE_FLEET`` is on. The gauges are ``mostrecent`` gauges
(prometheus_client multiprocess mode, https://prometheus.github.io/client_python/multiprocess/):
a label that was published once keeps its file entry, so a state, an engine or a class that
disappears is set to 0 rather than left at its last value.

Backlog is the audio-seconds the engines have admitted and not finished. The engines report
queued work per admission class as a job count, not as audio-seconds, so the per-class figure
is ``ot_dispatch_queued_jobs{class}`` and the audio-seconds backlog has no class label.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from dataclasses import field

from app.engine_client.fleet import EngineRecord
from app.engine_client.fleet import RegistryUnavailableError
from app.engine_client.fleet import fleet_enabled
from app.engine_client.fleet import registry

logger = logging.getLogger(__name__)

STATES = ("ready", "not_ready", "draining")


@dataclass(frozen=True)
class FleetSummary:
    """What the gauges show for one registry snapshot."""

    engines: dict[str, int]
    free_live_slots: dict[str, int]
    backlog_audio_seconds: float
    queued_jobs: dict[str, int] = field(default_factory=dict)


def engine_label(record: EngineRecord) -> str:
    """The ``engine`` label: the host of the engine's gRPC target."""
    return record.grpc.rsplit(":", 1)[0]


def summarize(records: Iterable[EngineRecord]) -> FleetSummary:
    """The gauges' values for ``records``: every state present, counts summed over engines."""
    engines = dict.fromkeys(STATES, 0)
    slots: dict[str, int] = {}
    queued: dict[str, int] = {}
    backlog = 0.0
    for r in records:
        engines[r.state] += 1
        slots[engine_label(r)] = slots.get(engine_label(r), 0) + r.live_slots_free
        backlog += r.inflight_audio_seconds
        for cls, depth in r.queue_depth.items():
            queued[cls] = queued.get(cls, 0) + depth
    return FleetSummary(engines, slots, backlog, queued)


_seen_lock = threading.Lock()
_seen_engines: set[str] = set()
_seen_classes: set[str] = set()


def refresh_fleet_metrics() -> None:
    """Publish the fleet gauges from the registry; a no-op without a fleet.

    An unreadable registry leaves the gauges as they were and is logged: the page still
    renders, and the dispatcher logs the same outage on the call path.
    """
    if not fleet_enabled():
        return
    try:
        summary = summarize(registry().records())
    except RegistryUnavailableError as exc:
        logger.warning("fleet metrics not refreshed: %s", exc)
        return
    publish(summary)


def publish(summary: FleetSummary) -> None:
    """Set the gauges to ``summary``, zeroing engines and classes that are gone."""
    from app.core import metrics

    with _seen_lock:
        for state, count in summary.engines.items():
            metrics.ot_dispatch_engines.labels(state=state).set(count)
        for engine in _seen_engines - summary.free_live_slots.keys():
            metrics.ot_fleet_free_live_slots.labels(engine=engine).set(0)
        for engine, slots in summary.free_live_slots.items():
            metrics.ot_fleet_free_live_slots.labels(engine=engine).set(slots)
        for cls in _seen_classes - summary.queued_jobs.keys():
            metrics.ot_dispatch_queued_jobs.labels(**{"class": cls}).set(0)
        for cls, depth in summary.queued_jobs.items():
            metrics.ot_dispatch_queued_jobs.labels(**{"class": cls}).set(depth)
        metrics.ot_dispatch_backlog_audio_seconds.set(summary.backlog_audio_seconds)
        _seen_engines.update(summary.free_live_slots)
        _seen_classes.update(summary.queued_jobs)
