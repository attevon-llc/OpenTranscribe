"""A recovery request that finds its user's lock held is queued again, not dropped (JOB-2).

``system.recover_user_files`` waits a bounded time for one user's lock, then used to report
itself skipped: the user's request (a click on "recover my files") was lost whenever another run
for that user outlasted the wait. The skipped users are now sent again after a delay, a bounded
number of times, and what could not be queued is still reported.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from tests.unit.jobs.test_task_recovery_service import _InMemoryLocks
from tests.unit.jobs.test_task_recovery_service import _wire_recovery

LOCK_7 = "system.recover_user_files:user:7"


def _recovery(monkeypatch, sent: list[dict[str, Any]]):
    locks = _InMemoryLocks()
    locks.held.add(LOCK_7)
    files = {7: [SimpleNamespace(id=1, user_id=7)], 8: [SimpleNamespace(id=2, user_id=8)]}
    recovered: list[Any] = []
    recovery = _wire_recovery(monkeypatch, locks, files, recovered)
    monkeypatch.setattr(
        recovery.recover_user_files_task,
        "apply_async",
        lambda **options: sent.append(options),
    )
    return recovery, recovered


def test_a_request_behind_a_held_lock_is_queued_again(monkeypatch):
    sent: list[dict[str, Any]] = []
    recovery, recovered = _recovery(monkeypatch, sent)

    summary = recovery.recover_user_files_task.run(7)

    assert [options["kwargs"]["user_id"] for options in sent] == [7]
    assert sent[0]["countdown"] == recovery.USER_RECOVERY_REQUEUE_DELAY_SECONDS
    assert sent[0]["kwargs"]["requeues"] == 1
    assert summary["users_requeued"] == [7]
    assert recovered == []


def test_the_sweep_queues_only_the_users_it_could_not_take(monkeypatch):
    sent: list[dict[str, Any]] = []
    recovery, recovered = _recovery(monkeypatch, sent)

    summary = recovery.recover_user_files_task.run()

    assert [f.id for f in recovered] == [2]
    assert [options["kwargs"]["user_id"] for options in sent] == [7]
    assert summary["users_skipped"] == [7]
    assert summary["users_requeued"] == [7]


def test_a_request_queued_too_often_is_reported_not_queued_again(monkeypatch):
    sent: list[dict[str, Any]] = []
    recovery, _ = _recovery(monkeypatch, sent)

    summary = recovery.recover_user_files_task.run(7, requeues=recovery.USER_RECOVERY_MAX_REQUEUES)

    assert sent == []
    assert summary["users_requeued"] == []
    assert summary["skipped"] is True


def test_a_tenant_scoped_request_keeps_its_scope_when_queued_again(monkeypatch):
    sent: list[dict[str, Any]] = []
    recovery, _ = _recovery(monkeypatch, sent)

    recovery.recover_user_files_task.run(7, tenant_scoped=True, organization_id=3)

    assert sent[0]["kwargs"]["tenant_scoped"] is True
    assert sent[0]["kwargs"]["organization_id"] == 3
