"""Search maintenance: each branch dispatches the right job, and a held lock skips the pass."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from app.services.search import search_task_queries
from app.services.speakers import speaker_label_backfill
from app.tasks.search import reindex_task
from app.tasks.search import search_maintenance_task as maint
from app.utils import task_lock


def _file(uuid: str, user_id: int):
    return SimpleNamespace(uuid=uuid, user_id=user_id)


@pytest.fixture
def world(monkeypatch):
    w = SimpleNamespace(
        completed=[],
        indexed=set(),
        reindex_running=False,
        dispatched=[],
        calls=[],
        facts=0,
    )

    @contextmanager
    def fake_scope():
        yield object()

    monkeypatch.setattr("app.db.session_utils.session_scope", fake_scope)
    monkeypatch.setattr(maint, "_dispatch_facts_backfill", lambda _db, _s: w.calls.append("facts"))
    monkeypatch.setattr(maint, "_run_label_resync_arm", lambda _db, _s: w.calls.append("labels"))
    monkeypatch.setattr(
        speaker_label_backfill,
        "backfill_llm_suggested_labels",
        lambda _db, _s: w.calls.append("llm"),
    )
    monkeypatch.setattr(maint, "_is_reindex_running", lambda: w.reindex_running)
    monkeypatch.setattr(
        search_task_queries, "completed_files_with_segments", lambda _db: w.completed
    )
    monkeypatch.setattr(maint, "_get_indexed_uuids", lambda: w.indexed)
    monkeypatch.setattr(maint, "_report_embedding_provenance", lambda _s: None)
    monkeypatch.setattr(maint, "_report_neural_bootstrap_state", lambda _s: None)
    monkeypatch.setattr(
        reindex_task.reindex_transcripts_task,
        "delay",
        lambda **kw: w.dispatched.append(kw),
    )
    return w


def test_unindexed_files_are_dispatched_once_per_user(world):
    world.completed = [_file("a", 1), _file("b", 1), _file("c", 2), _file("d", 2)]
    world.indexed = {"a", "c"}

    stats = maint._run_search_maintenance()

    assert sorted(world.dispatched, key=lambda k: k["user_id"]) == [
        {"user_id": 1, "file_uuids": ["b"]},
        {"user_id": 2, "file_uuids": ["d"]},
    ]
    assert (stats["unindexed_files"], stats["reindex_triggered"]) == (2, True)
    assert world.calls == ["facts", "llm", "labels"]


def test_a_fully_indexed_library_dispatches_nothing(world):
    world.completed = [_file("a", 1)]
    world.indexed = {"a"}

    stats = maint._run_search_maintenance()

    assert world.dispatched == [] and stats["reindex_triggered"] is False


def test_a_running_reindex_skips_dispatch_but_not_the_independent_arms(world):
    world.completed = [_file("a", 1)]
    world.reindex_running = True

    stats = maint._run_search_maintenance()

    assert world.dispatched == [] and stats["reindex_triggered"] is False
    assert world.calls == ["facts", "llm", "labels"]


def test_an_unreachable_index_is_not_treated_as_nothing_indexed(world, monkeypatch):
    world.completed = [_file("a", 1)]
    monkeypatch.setattr(maint, "_get_indexed_uuids", lambda: None)

    stats = maint._run_search_maintenance()

    assert world.dispatched == [] and stats["error"] == "opensearch_query_failed"


def test_a_crash_in_an_arm_is_reported_in_the_stats_not_raised(world, monkeypatch):
    def boom(_db, _s):
        raise RuntimeError("facts query broke")

    monkeypatch.setattr(maint, "_dispatch_facts_backfill", boom)

    assert maint._run_search_maintenance()["error"] == "facts query broke"


def test_no_completed_files_is_a_clean_noop(world):
    stats = maint._run_search_maintenance()

    assert stats["total_completed_files"] == 0 and world.dispatched == []


def test_a_broker_failure_for_one_user_does_not_stop_the_next(world, monkeypatch):
    from kombu.exceptions import OperationalError

    def delay(**kw):
        if kw["user_id"] == 1:
            raise OperationalError("broker down")
        world.dispatched.append(kw)

    monkeypatch.setattr(reindex_task.reindex_transcripts_task, "delay", delay)

    failed = maint._dispatch_reindex_tasks({1: ["a"], 2: ["b"]})

    assert failed == 1 and world.dispatched == [{"user_id": 2, "file_uuids": ["b"]}]


def test_the_facts_backfill_is_capped_and_idle_when_nothing_is_missing(monkeypatch):
    from app.tasks.ingest_artifacts import ingest_artifacts_task

    sent: list[int] = []
    monkeypatch.setattr(search_task_queries, "count_files_missing_facts", lambda _db: 5)
    monkeypatch.setattr(search_task_queries, "files_missing_facts", lambda _db, n: [9, 8, 7][:n])
    monkeypatch.setattr(
        ingest_artifacts_task, "dispatch_file_facts", lambda fid, priority=None: sent.append(fid)
    )
    stats: dict = {}

    maint._dispatch_facts_backfill(object(), stats, batch_size=2)

    assert sent == [9, 8] and stats["facts_backfill_dispatched"] == 2

    monkeypatch.setattr(search_task_queries, "count_files_missing_facts", lambda _db: 0)
    sent.clear()
    idle: dict = {}
    maint._dispatch_facts_backfill(object(), idle)
    assert sent == [] and idle["facts_backfill_dispatched"] == 0


def test_a_held_lock_skips_the_whole_pass(world, monkeypatch):
    @contextmanager
    def held(_key, timeout=0):
        yield False

    monkeypatch.setattr(task_lock.task_lock_manager, "acquire_lock", held)
    world.completed = [_file("a", 1)]

    result = maint.search_index_maintenance_task.run()

    assert result["skipped"] is True
    assert world.calls == [] and world.dispatched == []


def test_an_acquired_lock_runs_the_pass(world, monkeypatch):
    @contextmanager
    def free(_key, timeout=0):
        yield True

    monkeypatch.setattr(task_lock.task_lock_manager, "acquire_lock", free)

    result = maint.search_index_maintenance_task.run()

    assert result["total_completed_files"] == 0 and world.calls == ["facts", "llm", "labels"]
