"""The registered chunk-rebuild tasks, called through their task objects (usage guard rows).

``test_copy_rebuild.py`` covers the copy path and the services; this file calls the start,
batch, finalize, rollback and hourly maintenance tasks: the lock-busy skip, a batch of a run that
no longer holds the slot, the failed-verification answer, and the rollback-window retirement.
"""

from __future__ import annotations

import time
from contextlib import contextmanager

import pytest

from app.services.search import chunk_rebuild
from app.services.search import chunk_rebuild_run as runs
from app.services.search.chunk_rebuild_run import RebuildConflictError
from app.services.search.chunk_rebuild_run import RebuildState
from app.tasks.search import chunk_rebuild_task as task_module
from tests.unit.support._tenant_move_world import a_run
from tests.unit.support._tenant_move_world import build_world

pytestmark = pytest.mark.unit


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch):
    return build_world(monkeypatch)


@pytest.fixture
def lock(monkeypatch: pytest.MonkeyPatch):
    state = {"acquired": True}

    @contextmanager
    def fake(timeout: int, wait: int):
        yield state["acquired"]

    monkeypatch.setattr(task_module, "_structure_lock", fake)
    return state


@pytest.fixture
def finalize_sent(monkeypatch: pytest.MonkeyPatch):
    calls: list[tuple] = []
    monkeypatch.setattr(
        task_module.finalize_chunk_rebuild_task, "delay", lambda *a, **k: calls.append(a)
    )
    return calls


def _rebuild(world, **overrides):
    values = {
        "run_id": "rebuild-1",
        "kind": runs.RUN_KIND_REBUILD,
        "organization_id": None,
        "total_batches": 1,
    }
    values.update(overrides)
    return a_run(world, **values)


@pytest.mark.parametrize(
    "call",
    [
        lambda: task_module.start_chunk_rebuild_task.run("m", None, 1),
        lambda: task_module.finalize_chunk_rebuild_task.run("r"),
        lambda: task_module.rollback_chunk_rebuild_task.run("r"),
        lambda: task_module.maintain_chunk_index_task.run(),
    ],
    ids=["start", "finalize", "rollback", "maintain"],
)
def test_every_leg_skips_when_the_index_structure_lock_is_busy(world, lock, finalize_sent, call):
    lock["acquired"] = False

    assert call() == {"status": "skipped", "reason": "index_structure_lock_busy"}
    assert finalize_sent == []


def test_start_is_refused_when_another_run_holds_the_slot(world, lock, monkeypatch):
    monkeypatch.setattr(
        "app.services.search.chunk_index_migration.migrate_legacy_index", lambda: False
    )
    monkeypatch.setattr(
        "app.services.search.settings_service.get_search_embedding_model", lambda: "old"
    )

    def conflict(**kwargs):
        raise RebuildConflictError("A rebuild is already running.")

    monkeypatch.setattr(chunk_rebuild, "begin_rebuild", conflict)

    result = task_module.start_chunk_rebuild_task.run("new", None, 1)

    assert result["status"] == "refused"
    assert "already running" in result["reason"]


@pytest.fixture
def begin(world, lock, monkeypatch):
    """The start task's collaborators, with ``begin_rebuild`` answering ``run``."""

    def install(run, *, corpus):
        monkeypatch.setattr(
            "app.services.search.chunk_index_migration.migrate_legacy_index", lambda: False
        )
        monkeypatch.setattr(
            "app.services.search.settings_service.get_search_embedding_model", lambda: "old"
        )
        monkeypatch.setattr(chunk_rebuild, "begin_rebuild", lambda **kwargs: run)
        monkeypatch.setattr(task_module, "_corpus_bounds", lambda: corpus)

    return install


def test_start_finalizes_an_empty_corpus_without_a_batch(world, begin, finalize_sent, monkeypatch):
    run = _rebuild(world, total_batches=0)
    begin(run, corpus=(0, 0))
    monkeypatch.setattr(task_module, "_completed_ids_after", lambda last, max_id, limit: [])

    result = task_module.start_chunk_rebuild_task.run("new", None, 1)

    assert result == {"status": "dispatched", "run_id": run.run_id, "batches": 0}
    assert finalize_sent == [(run.run_id,)], "an empty corpus goes straight to the swap"


def test_start_pages_the_completed_ids_into_batch_messages(world, begin, monkeypatch):
    run = _rebuild(world)
    begin(run, corpus=(60, 60))
    pages = iter([[1, 2, 3], [4, 5], []])
    monkeypatch.setattr(
        task_module, "_completed_ids_after", lambda last, max_id, limit: next(pages)
    )
    batches: list[tuple] = []
    monkeypatch.setattr(
        task_module.chunk_rebuild_batch_task, "delay", lambda *a, **k: batches.append(a)
    )

    result = task_module.start_chunk_rebuild_task.run("new", None, 1)

    assert batches == [(run.run_id, [1, 2, 3]), (run.run_id, [4, 5])]
    assert result["batches"] == 3  # ceil(60 / 25): sized from the corpus, not from the pages


def test_a_batch_of_a_run_that_lost_the_slot_stands_down(world, finalize_sent, monkeypatch):
    run = _rebuild(world)
    loaded: list = []

    def load(ids):
        loaded.append(ids)
        return []

    monkeypatch.setattr(task_module, "_load_by_ids", load)
    runs.release_active(run.run_id)

    assert task_module.chunk_rebuild_batch_task.run(run.run_id, [1]) == {"status": "stood_down"}
    assert task_module.chunk_rebuild_batch_task.run("unknown", [1]) == {"status": "stood_down"}
    assert loaded == []


def test_the_last_batch_triggers_the_swap_and_a_failed_file_is_recorded(
    world, finalize_sent, monkeypatch
):
    run = _rebuild(world, total_batches=1)
    runs.reset_batch_count(run.run_id)
    monkeypatch.setattr(
        task_module,
        "_load_by_ids",
        lambda ids: [("good", {"x": 1}), ("bad", {"x": 2}), ("gone", None)],
    )

    def index(target, file_uuid, metadata, chunking=None):
        if file_uuid == "bad":
            raise RuntimeError("embedder down")

    monkeypatch.setattr(task_module, "_index_metadata", index)

    result = task_module.chunk_rebuild_batch_task.run(run.run_id, [1, 2, 3])

    assert result == {"status": "copied", "files": 3, "failed": 1}
    assert finalize_sent == [(run.run_id,)]


def test_finalize_ignores_a_run_that_is_not_building(world, lock, monkeypatch):
    swapped: list[str] = []
    monkeypatch.setattr(chunk_rebuild, "swap", lambda run, recopy: swapped.append(run.run_id))
    finished = _rebuild(world, state=RebuildState.SWAPPED.value)

    assert task_module.finalize_chunk_rebuild_task.run(finished.run_id) == {
        "status": "not_building"
    }
    assert task_module.finalize_chunk_rebuild_task.run("missing") == {"status": "not_building"}
    assert swapped == []


def test_finalize_swaps_a_building_run(world, lock, monkeypatch):
    swapped: list[str] = []
    monkeypatch.setattr(chunk_rebuild, "swap", lambda run, recopy: swapped.append(run.run_id))
    building = _rebuild(world)

    result = task_module.finalize_chunk_rebuild_task.run(building.run_id)

    assert result == {"status": "swapped", "live": building.target_index}
    assert swapped == [building.run_id]


def test_finalize_fails_the_run_when_verification_fails(world, lock, monkeypatch):
    run = _rebuild(world)
    failed: list[str] = []

    def diverged(r, recopy):
        raise chunk_rebuild.RebuildVerificationError("counts differ")

    monkeypatch.setattr(chunk_rebuild, "swap", diverged)
    monkeypatch.setattr(chunk_rebuild, "fail", lambda r, sentence: failed.append(sentence))

    result = task_module.finalize_chunk_rebuild_task.run(run.run_id)

    assert result == {"status": "failed", "reason": "RebuildVerificationError"}
    assert failed == ["The rebuilt index failed verification."]


def test_rollback_answers_for_an_unknown_run_a_refusal_and_a_success(world, lock, monkeypatch):
    run = _rebuild(world, state=RebuildState.SWAPPED.value)
    assert task_module.rollback_chunk_rebuild_task.run("missing") == {"status": "unknown_run"}

    def refuse(r, recopy):
        raise RebuildConflictError("outside the window")

    monkeypatch.setattr(chunk_rebuild, "rollback", refuse)
    assert task_module.rollback_chunk_rebuild_task.run(run.run_id) == {
        "status": "refused",
        "reason": "outside the window",
    }

    monkeypatch.setattr(chunk_rebuild, "rollback", lambda r, recopy: None)
    assert task_module.rollback_chunk_rebuild_task.run(run.run_id) == {
        "status": "rolled_back",
        "live": run.source_index,
    }


def test_maintain_is_idle_without_a_run_and_leaves_a_tenant_move_to_its_own_task(
    world, lock, monkeypatch
):
    monkeypatch.setattr(
        "app.services.search.chunk_index_migration.migrate_legacy_index", lambda: True
    )

    assert task_module.maintain_chunk_index_task.run() == {"status": "idle", "migrated": True}

    a_run(world)  # a tenant move holds the slot
    assert task_module.maintain_chunk_index_task.run() == {"status": "idle", "migrated": True}


def test_maintain_retires_the_previous_index_once_the_window_has_ended(world, lock, monkeypatch):
    monkeypatch.setattr(
        "app.services.search.chunk_index_migration.migrate_legacy_index", lambda: False
    )
    retired: list[str] = []
    monkeypatch.setattr(chunk_rebuild, "retire_previous", lambda run: retired.append(run.run_id))
    run = _rebuild(world, state=RebuildState.SWAPPED.value, swapped_at=time.time() - 10**9)

    result = task_module.maintain_chunk_index_task.run()

    assert result == {"status": "retired", "index": run.source_index}
    assert retired == [run.run_id]


def test_maintain_keeps_the_previous_index_inside_the_window(world, lock, monkeypatch):
    monkeypatch.setattr(
        "app.services.search.chunk_index_migration.migrate_legacy_index", lambda: False
    )
    retired: list[str] = []
    monkeypatch.setattr(chunk_rebuild, "retire_previous", lambda run: retired.append(run.run_id))
    _rebuild(world, state=RebuildState.SWAPPED.value, swapped_at=time.time())

    result = task_module.maintain_chunk_index_task.run()

    assert result["status"] == RebuildState.SWAPPED.value
    assert retired == []


def test_maintain_redispatches_the_swap_of_a_build_whose_batches_all_finished(
    world, lock, finalize_sent, monkeypatch
):
    monkeypatch.setattr(
        "app.services.search.chunk_index_migration.migrate_legacy_index", lambda: False
    )
    run = _rebuild(world, total_batches=1)
    runs.count_batch_done(run.run_id)

    result = task_module.maintain_chunk_index_task.run()

    assert result == {"status": "finalize_redispatched", "run_id": run.run_id}
    assert finalize_sent == [(run.run_id,)]
