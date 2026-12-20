"""The admin GPU panel's numbers come from the engines' registry records, never from nvidia-smi.

The registry is a fake Redis; ``subprocess.run`` is patched to raise, so any shell-out fails the test.
"""

from __future__ import annotations

import json
import subprocess
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from app.engine_client import fleet
from app.services.system import gpu_stats
from app.tasks.system import utility

pytestmark = pytest.mark.unit

GIB = 1024**3


def _record(name: str, grpc: str, **over: Any) -> dict[str, Any]:
    """A record as an engine writes it: ``engine_id`` is a fresh UUID per process, ``live_name`` the host name."""
    data: dict[str, Any] = {
        "version": 2,
        "engine_id": str(uuid.uuid5(uuid.NAMESPACE_DNS, name)),
        "address": f"http://{grpc.split(':')[0]}:8710",
        "grpc": grpc,
        "live_name": name,
        "family": "cuda-rtx30",
        "profile": "rtx3080ti-12g",
        "config_sha256": "0" * 64,
        "ready": True,
        "draining": False,
        "features": [],
        "loaded_models": [],
        "free_audio_seconds": 1000.0,
        "inflight_audio_seconds": 0.0,
        "queue_depth": {"interactive": 0},
        "live_slots_free": 2,
        "heartbeat_unix_ms": 1,
    }
    data.update(over)
    return data


def _gpu(index: int | None, **over: Any) -> dict[str, Any]:
    gpu: dict[str, Any] = {
        "name": "NVIDIA RTX A6000",
        "uuid": f"GPU-{index}",
        "index": index,
        "memory_total_bytes": 48 * GIB,
        "memory_used_bytes": 12 * GIB,
        "utilization_percent": 37,
        "temperature_c": 61,
    }
    gpu.update(over)
    return gpu


class _FakeRedis:
    def __init__(self, records: list[dict[str, Any]]) -> None:
        self.data = {f"engine:{r['engine_id']}": json.dumps(r).encode() for r in records}
        self.stored: dict[str, str] = {}
        self.ttls: dict[str, int] = {}
        self.published: list[tuple[str, str]] = []

    def scan_iter(self, match: str, count: int) -> list[str]:
        return list(self.data)

    def mget(self, keys: list[str]) -> list[bytes | None]:
        return [self.data.get(k) for k in keys]

    def get(self, _key: str) -> None:
        return None

    def setex(self, key: str, ttl: int, value: str) -> None:
        self.stored[key] = value
        self.ttls[key] = ttl

    def publish(self, channel: str, message: str) -> None:
        self.published.append((channel, message))

    def delete(self, *_keys: str) -> None:
        return None


@pytest.fixture(autouse=True)
def _no_subprocess(monkeypatch):
    def _boom(*_a, **_k):
        raise AssertionError("the panel must not shell out to nvidia-smi")

    monkeypatch.setattr(subprocess, "run", _boom)


def _install(monkeypatch, redis: _FakeRedis) -> None:
    monkeypatch.setattr(utility, "get_redis", lambda: redis)
    fake_app = SimpleNamespace(backend=SimpleNamespace(client=redis))
    monkeypatch.setattr(utility, "celery_app", fake_app)
    monkeypatch.setattr("app.core.celery.celery_app", fake_app)
    monkeypatch.setattr("app.core.redis.get_request_redis", lambda: redis)


def test_two_engines_give_two_entries_named_by_host_not_by_uuid(monkeypatch):
    # The record id is a fresh uuid per process, so the order and the name come from the host name.
    redis = _FakeRedis(
        [
            _record("ot-engine-b", "b:1", gpu=_gpu(2)),
            _record("ot-engine", "a:1", gpu=_gpu(1)),
        ]
    )
    _install(monkeypatch, redis)

    stats = utility.update_gpu_stats.run()

    assert [s["engine"] for s in stats] == ["ot-engine", "ot-engine-b"]
    assert [s["device_id"] for s in stats] == [1, 2]
    assert stats[0]["name"] == "NVIDIA RTX A6000"
    assert stats[0]["memory_percent"] == "25.0%"
    assert stats[0]["utilization_percent"] == "37%"
    assert stats[0]["temperature_celsius"] == 61
    assert all(s["available"] is True and s["status"] == "ok" for s in stats)
    assert json.loads(redis.stored["gpu_stats"]) == stats
    assert redis.ttls["gpu_stats"] == 600, "TTL must outlive the 5-minute beat interval"
    ((channel, payload),) = redis.published
    message = json.loads(payload)
    assert channel == "websocket_notifications"
    assert (message["type"], message["broadcast"], message["data"]) == (
        "gpu_stats_update",
        True,
        stats,
    )


def test_a_broadcast_failure_does_not_lose_the_redis_write(monkeypatch):
    redis = _FakeRedis([_record("ot-engine", "a:1", gpu=_gpu(1))])
    _install(monkeypatch, redis)

    def _broken():
        raise RedisConnectionError("redis pubsub down")

    monkeypatch.setattr(utility, "get_redis", _broken)

    result = utility.update_gpu_stats.run()

    assert json.loads(redis.stored["gpu_stats"]) == result
    assert result[0]["available"] is True


def test_a_cpu_engine_reads_as_no_gpu(monkeypatch):
    _install(monkeypatch, _FakeRedis([_record("ot-engine", "a:1", family="cpu")]))

    (entry,) = utility.update_gpu_stats.run()

    assert entry == {"available": False, "status": "no_gpu", "engine": "ot-engine"}


def test_a_gpu_engine_without_a_sample_yet_is_waiting_not_cpu(monkeypatch):
    _install(monkeypatch, _FakeRedis([_record("ot-engine", "a:1")]))

    (entry,) = utility.update_gpu_stats.run()

    assert entry["status"] == "waiting"
    assert entry["loading"] is True  # keeps the CPU-mode banner off during the first seconds
    assert entry["engine"] == "ot-engine"


def test_no_engine_record_says_the_engine_is_not_reporting(monkeypatch):
    _install(monkeypatch, _FakeRedis([]))

    (entry,) = utility.update_gpu_stats.run()

    assert entry == {"available": False, "status": "engine_not_reporting"}


def test_an_entry_that_is_not_available_is_cached_only_briefly(monkeypatch):
    redis = _FakeRedis([_record("ot-engine", "a:1")])
    _install(monkeypatch, redis)

    utility.update_gpu_stats.run()

    assert redis.ttls["gpu_stats"] <= 30


def test_none_values_are_null_for_the_frontend_to_label():
    record = fleet.parse_record(
        json.dumps(
            _record(
                "ot-engine",
                "a:1",
                gpu=_gpu(
                    0,
                    memory_total_bytes=None,
                    memory_used_bytes=None,
                    utilization_percent=None,
                    temperature_c=None,
                ),
            )
        )
    )
    assert record is not None

    (entry,) = gpu_stats.gpu_stats_from_records([record])

    assert entry["available"] is True
    for key in (
        "memory_total",
        "memory_used",
        "memory_free",
        "memory_percent",
        "utilization_percent",
        "temperature_celsius",
    ):
        assert entry[key] is None, key


def test_direct_read_uses_the_registry_and_the_short_ttl(monkeypatch):
    from app.api.endpoints.system import admin_system_metrics

    redis = _FakeRedis([_record("ot-engine", "a:1", gpu=_gpu(1))])
    _install(monkeypatch, redis)

    (entry,) = admin_system_metrics.get_gpu_usage()
    assert entry["device_id"] == 1
    assert entry["engine"] == "ot-engine"
    assert redis.ttls["gpu_stats"] == 600

    waiting = _FakeRedis([_record("ot-engine", "a:1")])
    _install(monkeypatch, waiting)
    admin_system_metrics.get_gpu_usage()
    assert waiting.ttls["gpu_stats"] <= 30


@pytest.mark.parametrize(
    "over",
    [
        {},
        {"future_key": {"x": 1}},
        {"gpu": "not an object"},
        {"gpu": {"name": 5, "memory_total_bytes": "many"}},
    ],
)
def test_older_newer_and_malformed_records_stay_routable(over):
    record = fleet.parse_record(json.dumps(_record("ot-engine", "a:1", **over)))

    assert record is not None
    assert record.ready is True
    assert record.gpu is None
