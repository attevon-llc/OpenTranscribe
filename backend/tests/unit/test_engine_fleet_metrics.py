"""The fleet gauges on the API's ``/metrics``: the arithmetic, gone engines, and the off switch."""

from __future__ import annotations

import json
from typing import Any

import pytest
from prometheus_client import REGISTRY

from app.engine_client import client as engine_client
from app.engine_client import dispatch
from app.engine_client import fleet
from app.engine_client import fleet_metrics

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("fleet_metrics")]


def rec(engine_id: str, grpc: str, **over: Any) -> fleet.EngineRecord:
    data: dict[str, Any] = {
        "version": 2,
        "engine_id": engine_id,
        "address": "http://x:8710",
        "grpc": grpc,
        "live_name": "ot-engine",
        "family": "",
        "profile": "cpu",
        "config_sha256": "",
        "ready": True,
        "draining": False,
        "features": [],
        "loaded_models": [],
        "free_audio_seconds": 0.0,
        "inflight_audio_seconds": 0.0,
        "queue_depth": {},
        "live_slots_free": 0,
        "heartbeat_unix_ms": 1,
    }
    data.update(over)
    parsed = fleet.parse_record(json.dumps(data))
    assert parsed is not None
    return parsed


def sample(name: str, **labels: str) -> float | None:
    return REGISTRY.get_sample_value(name, labels)


def test_the_backlog_slots_queue_and_states_are_summed_over_engines() -> None:
    summary = fleet_metrics.summarize(
        [
            rec(
                "a",
                "ot-engine:8711",
                inflight_audio_seconds=120.5,
                live_slots_free=2,
                queue_depth={"interactive": 1, "bulk": 4},
            ),
            rec(
                "b",
                "ot-engine-b:8711",
                inflight_audio_seconds=30.0,
                live_slots_free=1,
                queue_depth={"bulk": 2, "backfill": 7},
                draining=True,
            ),
            rec("c", "ot-engine-c:8711", ready=False, inflight_audio_seconds=0.5),
        ]
    )
    assert summary.backlog_audio_seconds == pytest.approx(151.0)
    assert summary.engines == {"ready": 1, "not_ready": 1, "draining": 1}
    assert summary.free_live_slots == {"ot-engine": 2, "ot-engine-b": 1, "ot-engine-c": 0}
    assert summary.queued_jobs == {"interactive": 1, "bulk": 6, "backfill": 7}


def test_an_empty_fleet_reports_every_state_as_zero() -> None:
    summary = fleet_metrics.summarize([])
    assert summary.engines == {"ready": 0, "not_ready": 0, "draining": 0}
    assert summary.backlog_audio_seconds == 0.0


def test_an_engine_that_left_is_published_as_zero_not_its_last_value() -> None:
    fleet_metrics.publish(
        fleet_metrics.summarize(
            [rec("a", "gone-engine:8711", live_slots_free=3, queue_depth={"gone-class": 5})]
        )
    )
    assert sample("ot_fleet_free_live_slots", engine="gone-engine") == 3
    fleet_metrics.publish(fleet_metrics.summarize([rec("b", "kept-engine:8711")]))
    assert sample("ot_fleet_free_live_slots", engine="gone-engine") == 0
    assert sample("ot_dispatch_queued_jobs", **{"class": "gone-class"}) == 0
    assert sample("ot_dispatch_engines", state="ready") == 1


def test_without_the_fleet_the_registry_is_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OT_ENGINE_FLEET", raising=False)

    reads: list[int] = []

    def counted() -> fleet.Registry:
        reads.append(1)
        return fleet.Registry(lambda: None)

    monkeypatch.setattr(fleet_metrics, "registry", counted)
    fleet_metrics.refresh_fleet_metrics()
    assert reads == []


def test_each_pick_is_timed_on_the_latency_histogram() -> None:
    records = (rec("a", "a:1"),)

    class View(fleet.Registry):
        def records(self) -> tuple[fleet.EngineRecord, ...]:
            return records

    view = View(lambda: None)
    before = sample("ot_dispatch_latency_seconds_count") or 0.0
    d = dispatch.Dispatcher(lambda: view, observe=engine_client._observe_dispatch)
    assert d.pick_target() == "a:1"
    assert d.pick_target() == "a:1"
    assert sample("ot_dispatch_latency_seconds_count") == before + 2
