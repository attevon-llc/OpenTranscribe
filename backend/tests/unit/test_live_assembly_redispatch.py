"""The assembly re-dispatch sweep's decisions (issue #69): which stuck assemblies are queued again.

No storage and no database: the listing, the query and the queue are recorders, so what is
asserted is which session is queued and what is remembered about it. The query itself runs
against Postgres in ``test_live_sweeper.py`` and ``test_live_session_query_plans.py``
(``scripts/test/run-backend-tests.sh --throwaway-db``).
"""

from __future__ import annotations

import contextlib
import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest

from app.services.live import assembly_queries as aq
from app.services.live import assembly_redispatch as rd

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
FILES = [uuid_pkg.UUID(int=n) for n in range(1, 6)]


@contextlib.contextmanager
def _factory():
    yield object()


def _pending(n: int, *, ended_ago_s: float, **archive) -> aq.PendingAssembly:
    return aq.PendingAssembly(
        session_id=n,
        session_uuid=uuid_pkg.UUID(int=100 + n),
        ended_at=NOW - timedelta(seconds=ended_ago_s),
        archive={"layout": "segments", **archive},
    )


class _Rig:
    def __init__(self, monkeypatch, pending: list[aq.PendingAssembly]) -> None:
        self.queued: list[str] = []
        self.merged: list[tuple[list[int], dict]] = []
        self.asked: list[list[uuid_pkg.UUID]] = []
        self.fail_for: set[str] = set()

        def pending_of(_db, file_uuids):
            self.asked.append(list(file_uuids))
            return pending

        monkeypatch.setattr(aq, "pending_assemblies", pending_of)
        monkeypatch.setattr(
            aq,
            "merge_archive_many",
            lambda _db, ids, fields: self.merged.append((list(ids), fields)),
        )

    def _assemble(self, session_uuid: str) -> str:
        if session_uuid in self.fail_for:
            raise RuntimeError("broker down")
        self.queued.append(session_uuid)
        return "task"

    def sweep(self, **kw) -> rd.RedispatchReport:
        return rd.sweep(
            _factory,
            self._assemble,
            now=NOW,
            list_parts=lambda: set(FILES),
            **kw,
        )


def test_an_assembly_nobody_ran_for_a_while_is_queued_again(monkeypatch) -> None:
    rig = _Rig(monkeypatch, [_pending(1, ended_ago_s=rd.STALE_AFTER_S + 60)])
    report = rig.sweep()
    assert rig.queued == [str(uuid_pkg.UUID(int=101))]
    assert (report.examined, report.queued, report.failed) == (1, 1, 0)


def test_the_queue_time_is_remembered_so_the_next_tick_leaves_it_alone(monkeypatch) -> None:
    rig = _Rig(monkeypatch, [_pending(1, ended_ago_s=rd.STALE_AFTER_S + 60)])
    rig.sweep()
    assert rig.merged == [([1], {rd.QUEUED_AT: NOW.isoformat()})]


def test_an_assembly_that_ended_a_moment_ago_is_left_to_its_own_task(monkeypatch) -> None:
    rig = _Rig(monkeypatch, [_pending(1, ended_ago_s=rd.STALE_AFTER_S - 60)])
    assert rig.sweep().queued == 0
    assert rig.queued == [] and rig.merged == []


def test_a_recent_queueing_counts_even_when_the_session_ended_long_ago(monkeypatch) -> None:
    queued_at = (NOW - timedelta(seconds=rd.STALE_AFTER_S - 60)).isoformat()
    rig = _Rig(monkeypatch, [_pending(1, ended_ago_s=86400, **{rd.QUEUED_AT: queued_at})])
    assert rig.sweep().queued == 0


def test_an_old_queueing_does_not_hide_a_stuck_assembly(monkeypatch) -> None:
    queued_at = (NOW - timedelta(seconds=rd.STALE_AFTER_S + 60)).isoformat()
    rig = _Rig(monkeypatch, [_pending(1, ended_ago_s=86400, **{rd.QUEUED_AT: queued_at})])
    assert rig.sweep().queued == 1


def test_a_session_whose_assembly_was_refused_is_never_queued_again(monkeypatch) -> None:
    rig = _Rig(monkeypatch, [_pending(1, ended_ago_s=86400, assembly_error=True)])
    report = rig.sweep()
    assert rig.queued == [] and report.queued == 0


def test_a_session_with_no_end_time_counts_as_stale(monkeypatch) -> None:
    stuck = aq.PendingAssembly(1, uuid_pkg.UUID(int=101), None, {"layout": "segments"})
    rig = _Rig(monkeypatch, [stuck])
    assert rig.sweep().queued == 1


def test_one_failed_queueing_does_not_stop_the_others(monkeypatch) -> None:
    rig = _Rig(
        monkeypatch,
        [_pending(1, ended_ago_s=9999), _pending(2, ended_ago_s=9999)],
    )
    rig.fail_for = {str(uuid_pkg.UUID(int=101))}
    report = rig.sweep()
    assert rig.queued == [str(uuid_pkg.UUID(int=102))]
    assert (report.queued, report.failed) == (1, 1)
    assert [i for ids, _ in rig.merged for i in ids] == [2]


def test_a_tick_queues_at_most_max_queued(monkeypatch) -> None:
    rig = _Rig(monkeypatch, [_pending(n, ended_ago_s=9999) for n in range(1, 5)])
    report = rig.sweep(max_queued=2)
    assert len(rig.queued) == 2 and report.queued == 2


def test_nothing_listed_asks_the_database_nothing(monkeypatch) -> None:
    rig = _Rig(monkeypatch, [])
    report = rd.sweep(_factory, rig._assemble, now=NOW, list_parts=set)
    assert rig.asked == [] and report.examined == 0


def test_the_uuids_are_asked_in_bounded_batches(monkeypatch) -> None:
    rig = _Rig(monkeypatch, [])
    rig.sweep(batch=2)
    assert [len(chunk) for chunk in rig.asked] == [2, 2, 1]


def test_the_sessions_queued_in_one_batch_are_stamped_in_one_statement(monkeypatch) -> None:
    rig = _Rig(monkeypatch, [_pending(n, ended_ago_s=9999) for n in range(1, 4)])
    rig.sweep()
    assert rig.merged == [([1, 2, 3], {rd.QUEUED_AT: NOW.isoformat()})]
