"""The loaded-model report a worker files under its node name (#1246).

Real Redis for the round trip. No worker writes a report any more (GPU models load in
``ot-engine``, not in a Celery worker); the store and its reader are what is pinned here.
"""

from __future__ import annotations

import json
from datetime import datetime

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from app.services.local_models import worker_report

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("local_model_redis")]


@pytest.fixture
def client(local_model_redis):
    for key in local_model_redis.scan_iter(match=f"{worker_report.KEY_PREFIX}*"):
        local_model_redis.delete(key)
    return local_model_redis


def _seed(client, worker: str, model: str, ready_at: str = "2026-12-06T10:00:00+00:00") -> None:
    """A record in the shape older workers wrote (nothing writes one in v0.8.0)."""
    client.set(
        f"{worker_report.KEY_PREFIX}{worker}",
        json.dumps({"model": model, "ready_at": ready_at}),
    )


def test_a_record_reads_back_with_its_node_name_and_a_timestamp(client):
    _seed(client, "gpu-transcription@abc", "large-v3-turbo")

    reports = worker_report.read_loaded_models(client)

    assert len(reports) == 1
    assert reports[0]["worker"] == "gpu-transcription@abc"
    assert reports[0]["model"] == "large-v3-turbo"
    assert datetime.fromisoformat(reports[0]["ready_at"]).tzinfo is not None


def test_an_unreadable_record_is_skipped_not_fatal(client):
    client.set(f"{worker_report.KEY_PREFIX}broken@x", "not json")
    client.set(f"{worker_report.KEY_PREFIX}partial@x", json.dumps({"model": "tiny"}))
    _seed(client, "gpu-scaled@ok", "small")

    reports = worker_report.read_loaded_models(client)

    assert [r["worker"] for r in reports] == ["gpu-scaled@ok"]


class _DownRedis:
    def scan_iter(self, *args, **kwargs):
        raise RedisConnectionError("redis is down")


def test_a_dead_redis_never_stops_a_page_loading():
    assert worker_report.read_loaded_models(_DownRedis()) == []
