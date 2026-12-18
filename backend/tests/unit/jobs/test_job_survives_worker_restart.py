"""A job whose worker was killed mid-run is re-sent, runs again and completes (issue #1067).

The pieces are proved one by one in ``test_lost_task_replay.py``; this walks the whole life of one
run: recorded and beaten, the worker dies, the sweep re-sends it exactly once, the replay starts
on another worker and finishes, and nothing is left to replay afterwards.
"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

from app.core import task_replay as tr
from app.services.jobs import lost_task_reclaim as reclaim
from tests.unit.support._fake_liveness_redis import FakeRedis
from tests.unit.support._fake_liveness_redis import install_fake_redis

NAME = "detect_speaker_attributes"


class _Worker:
    """Hashable, with what the worker-side hooks read."""

    priority = None

    def __init__(self) -> None:
        self.name = NAME
        self.request = SimpleNamespace(
            delivery_info={"routing_key": "cpu", "priority": 4}, is_eager=False
        )


@pytest.fixture
def redis(monkeypatch) -> FakeRedis:
    fake = install_fake_redis(monkeypatch)
    monkeypatch.setattr(tr, "_ensure_beat_thread", lambda: None)
    monkeypatch.setattr(tr, "_running", set())
    monkeypatch.setattr(reclaim, "_task_row_is_terminal", lambda task_id: False)
    monkeypatch.setattr(reclaim, "_mark_task_row", lambda *a: None)
    return fake


def test_an_interrupted_job_is_resent_once_runs_again_and_completes(redis):
    worker = _Worker()
    tr.on_task_start(worker, "job-1", ["file-uuid", 7], {})

    # the worker is killed: no heartbeat, no postrun
    redis.lapse(tr.HEARTBEAT_KEY.format(task_id="job-1"))
    record = json.loads(redis.hget(tr.REPLAY_HASH, "job-1"))
    record["recorded_at"] = time.time() - 600
    redis.hset(tr.REPLAY_HASH, "job-1", json.dumps(record))

    sent: list[tuple[str, dict]] = []
    reclaim.reclaim_lost_tasks(send_task=lambda name, **kw: sent.append((name, kw)))
    assert sent == [
        (
            NAME,
            {
                "args": ["file-uuid", 7],
                "kwargs": {},
                "task_id": "job-1",
                "queue": "cpu",
                "priority": 4,
            },
        )
    ]

    # the replay starts on another worker with the same id, and finishes
    tr.on_task_start(worker, "job-1", ["file-uuid", 7], {})
    assert json.loads(redis.hget(tr.REPLAY_HASH, "job-1"))["attempt"] == 1
    tr.on_task_end(worker, "job-1")

    assert redis.hget(tr.REPLAY_HASH, "job-1") is None, "a finished replay left its record"
    again: list[tuple[str, dict]] = []
    summary = reclaim.reclaim_lost_tasks(send_task=lambda name, **kw: again.append((name, kw)))
    assert again == [] and summary["records"] == 0, "a completed job was replayed again"
