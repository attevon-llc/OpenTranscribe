"""One admin redaction reindex at a time: a second trigger is told one is already running.

``POST /api/admin/redaction-policy/reindex`` published ``redaction.reindex_all`` with no lock,
and the task sends one ``redaction.detect`` per stale file. A double click, or a second admin,
therefore queued two detector scans of every file, each able to bill the owner's LLM
detector. The trigger now claims the run's lease (``app/utils/redis_lease.py``, the lease
``task_lock`` uses) and hands its token to the task, which holds it while it dispatches.

The lease store is an in-memory stand-in with redis-py ``Lock``'s owner semantics; the route
handler and the task body are the real code. No database: the file query is a stand-in.
"""

from __future__ import annotations

import contextlib
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import redis

from app import models
from app.api.endpoints.redaction import redaction_settings
from app.tasks.redaction import redaction_task


class _Leases:
    """Owner-checked leases by key, like redis-py ``Lock`` against one Redis."""

    def __init__(self) -> None:
        self.owner: dict[str, str] = {}

    def make(self, _client, key: str, _ttl: float, _blocking_timeout: float = 0) -> _Lease:
        return _Lease(self, key, None)

    def adopt(self, _client, key: str, _ttl: float, token: str) -> _Lease:
        return _Lease(self, key, token)


class _Lease:
    def __init__(self, store: _Leases, key: str, token: str | None) -> None:
        self.store, self.key, self.token = store, key, token

    def acquire(self, blocking: bool = True, token: str | None = None) -> bool:
        if self.key in self.store.owner:
            return False
        self.token = token or uuid.uuid4().hex
        self.store.owner[self.key] = self.token
        return True

    def reacquire(self) -> bool:
        if self.store.owner.get(self.key) != self.token:
            raise redis.exceptions.LockNotOwnedError("not owned")
        return True

    def release(self) -> None:
        if self.store.owner.get(self.key) != self.token:
            raise redis.exceptions.LockNotOwnedError("not owned")
        del self.store.owner[self.key]


@pytest.fixture
def reindex(monkeypatch):
    """The trigger and the task, with the queue, the lease store and the file query faked."""
    leases = _Leases()
    published: list[dict] = []
    scans: list[int] = []
    stale_files = [(101, 7), (102, 8)]

    monkeypatch.setattr(redaction_task, "make_lease_lock", leases.make, raising=False)
    monkeypatch.setattr(redaction_task, "adopt_lease_lock", leases.adopt, raising=False)
    monkeypatch.setattr(redaction_task, "get_request_redis", MagicMock, raising=False)
    monkeypatch.setattr(
        redaction_task.redaction_reindex_all_task, "delay", lambda **kw: published.append(kw)
    )
    monkeypatch.setattr(
        redaction_task.redaction_detect_task,
        "delay",
        lambda file_id, user_id, only_stale: scans.append(file_id),
    )
    query = MagicMock()
    query.filter.return_value = query
    query.all.return_value = stale_files
    session = MagicMock()
    session.query.return_value = query
    monkeypatch.setattr(
        "app.db.session_utils.session_scope", lambda: contextlib.nullcontext(session)
    )
    admin = models.User(email="admin@example.com")

    def trigger() -> dict:
        return redaction_settings.trigger_redaction_reindex(only_stale=True, current_user=admin)

    def run_published() -> list[dict]:
        return [redaction_task.redaction_reindex_all_task.run(**kw) for kw in published]

    return SimpleNamespace(
        trigger=trigger,
        run_published=run_published,
        published=published,
        scans=scans,
        monkeypatch=monkeypatch,
    )


def test_a_second_trigger_while_a_run_is_queued_is_told_it_is_already_running(reindex):
    first = reindex.trigger()
    second = reindex.trigger()

    assert len(reindex.published) == 1
    assert first["status"] == "dispatched"
    assert second["status"] == "already_running"
    assert second["only_stale"] is True


def test_two_triggers_scan_each_file_once_and_the_run_frees_the_next(reindex):
    reindex.trigger()
    reindex.trigger()
    results = reindex.run_published()

    assert reindex.scans == [101, 102]
    assert results == [{"status": "dispatched", "files": 2}]
    assert reindex.trigger()["status"] == "dispatched"


@pytest.mark.parametrize("only_stale", [True, False])
def test_the_backfill_tells_each_scan_whether_a_current_file_may_be_skipped(reindex, only_stale):
    """Only a stale-only backfill lets ``redaction.detect`` skip a file that is already current;
    a forced reindex (``only_stale=False``) must still scan every file."""
    asked: list[bool] = []
    reindex.monkeypatch.setattr(
        redaction_task.redaction_detect_task,
        "delay",
        lambda file_id, user_id, only_stale: asked.append(only_stale),
    )

    redaction_task.redaction_reindex_all_task.run(only_stale=only_stale)

    assert asked == [only_stale, only_stale]


def test_an_overlapping_task_run_without_the_claim_scans_nothing(reindex):
    """A run sent some other way (a redelivery) while the claimed run is still dispatching."""
    overlapping: list[dict] = []
    started: list[int] = []
    real_scan = redaction_task.redaction_detect_task.delay

    def _scan_then_overlap(file_id: int, user_id: int, only_stale: bool) -> None:
        real_scan(file_id=file_id, user_id=user_id, only_stale=only_stale)
        if not started:  # the overlapping run starts once, while the first is mid-dispatch
            started.append(file_id)
            overlapping.append(redaction_task.redaction_reindex_all_task.run(only_stale=True))

    reindex.trigger()
    reindex.monkeypatch.setattr(redaction_task.redaction_detect_task, "delay", _scan_then_overlap)
    reindex.run_published()

    assert reindex.scans == [101, 102]
    assert overlapping == [{"status": "already_running", "files": 0}]
