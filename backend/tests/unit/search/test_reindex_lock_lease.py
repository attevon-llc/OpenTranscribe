"""The reindex lock is renewed while batches run, not only while the coordinator dispatches (JOB-2).

``reindex_lock:{user_id}`` is set with a one-hour expiry by the coordinator, which returns as soon
as it has queued the batches. A reindex of a large library runs longer than that, so the lock
lapsed under running batches and the next maintenance tick started a second run. The batch
worker now renews the lock, while the run still owns it.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.services.search.reindex_lock import REINDEX_LOCK_KEY

USER_ID = 5
RUN_ID = "run-a"


class _Redis:
    def __init__(self) -> None:
        self.strings: dict[str, str] = {}
        self.ttls: dict[str, int] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self.sets: dict[str, set[str]] = {}

    def get(self, key: str) -> str | None:
        return self.strings.get(key)

    def expire(self, key: str, seconds: int) -> int:
        self.ttls[key] = seconds
        return 1

    def hget(self, key: str, field: str) -> str | None:
        return self.hashes.get(key, {}).get(field)

    def hincrby(self, key: str, field: str, amount: int = 1) -> int:
        entry = self.hashes.setdefault(key, {})
        entry[field] = str(int(entry.get(field, 0)) + amount)
        return int(entry[field])

    def sadd(self, key: str, *values: str) -> int:
        self.sets.setdefault(key, set()).update(values)
        return len(values)


class _Tracker:
    def __init__(self, **kwargs: Any) -> None:
        pass

    @staticmethod
    def get_state(task_type: str, user_id: int) -> None:
        return None

    def start(self, message: str = "") -> None:
        pass


@pytest.fixture
def redis(monkeypatch: pytest.MonkeyPatch) -> _Redis:
    from app.tasks.search import reindex_run_state
    from app.tasks.search import reindex_task

    fake = _Redis()
    lock_key = REINDEX_LOCK_KEY.format(user_id=USER_ID)
    fake.strings[lock_key] = RUN_ID
    fake.ttls[lock_key] = 30  # nearly lapsed: the run has been going for almost an hour
    monkeypatch.setattr(reindex_task, "get_redis", lambda: fake)
    monkeypatch.setattr(reindex_run_state, "get_redis", lambda: fake)
    monkeypatch.setattr("app.services.jobs.progress_tracker.ProgressTracker", _Tracker)
    monkeypatch.setattr(reindex_task, "_send_reindex_progress", lambda *a, **k: None)
    monkeypatch.setattr(reindex_task, "_is_cancellation_requested", lambda *a, **k: False)
    monkeypatch.setattr(reindex_task, "_handle_reindex_completion", lambda *a, **k: None)
    monkeypatch.setattr(reindex_task, "_load_reindex_page", lambda ids: [("f", None)] * len(ids))
    return fake


def test_a_running_batch_renews_the_lock_its_run_holds(redis: _Redis) -> None:
    from app.tasks.search import reindex_task

    reindex_task.reindex_batch_task.run([1, 2, 3], USER_ID, RUN_ID)

    assert redis.ttls[REINDEX_LOCK_KEY.format(user_id=USER_ID)] == 3600


def test_a_batch_does_not_renew_a_lock_another_run_now_holds(redis: _Redis) -> None:
    from app.tasks.search import reindex_task

    lock_key = REINDEX_LOCK_KEY.format(user_id=USER_ID)
    redis.strings[lock_key] = "run-b"

    reindex_task.reindex_batch_task.run([1], USER_ID, RUN_ID)

    assert redis.ttls[lock_key] == 30
