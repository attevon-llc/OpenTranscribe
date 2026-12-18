"""A tenant move survives a worker restart (#978 SM-C).

Every step is idempotent and heartbeat-marked; the hourly maintenance re-drives a move that holds
the slot but has made no progress. Pinned: nothing is re-dispatched while the heartbeat is alive
(a long copy is never doubled), each stalled state is re-driven the one right way, the batch of a
cancelled or superseded move stands down, and a re-dispatched build skips files the target holds.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services.search import chunk_rebuild_run as runs
from app.services.search import tenant_move_progress as progress
from app.services.search.chunk_rebuild_run import RebuildState
from app.tasks.search import tenant_move_task
from tests.unit.support._tenant_move_world import ORG
from tests.unit.support._tenant_move_world import a_run
from tests.unit.support._tenant_move_world import build_world

pytestmark = pytest.mark.unit


@pytest.fixture
def move_world(monkeypatch: pytest.MonkeyPatch):
    return build_world(monkeypatch)


@pytest.fixture
def dispatched(monkeypatch: pytest.MonkeyPatch):
    sent: list[tuple[str, tuple]] = []

    def task(name: str):
        return SimpleNamespace(delay=lambda *a, **k: sent.append((name, a)), apply_async=None)

    monkeypatch.setattr(tenant_move_task, "tenant_move_batch_task", task("batch"))
    monkeypatch.setattr(tenant_move_task, "finalize_tenant_move_task", task("finalize"))
    monkeypatch.setattr(tenant_move_task, "rollback_tenant_move_task", task("rollback"))
    return sent


def test_a_move_that_is_making_progress_is_left_alone(move_world, dispatched):
    run = a_run(move_world)
    progress.touch(run.run_id)

    assert tenant_move_task._redrive(run) == "alive"
    assert dispatched == []


def test_a_stalled_build_whose_batches_all_finished_is_finalized(move_world, dispatched):
    run = a_run(move_world, total_batches=2)
    progress.clear(run.run_id)
    runs.count_batch_done(run.run_id)
    runs.count_batch_done(run.run_id)

    assert tenant_move_task._redrive(run) == "finalize_redispatched"
    assert dispatched == [("finalize", (run.run_id,))]


def test_a_stalled_build_re_dispatches_its_batches_that_skip_what_the_target_holds(
    move_world, dispatched
):
    world = move_world
    from app.services.search.tenant_move_queries import FileStanding

    for number in range(1, 4):
        world.db.files[f"f{number}"] = FileStanding(number, True, ORG)
    run = a_run(world, total_batches=3)
    progress.clear(run.run_id)
    runs.count_batch_done(run.run_id)

    assert tenant_move_task._redrive(run) == "batches_redispatched"

    [(name, args)] = dispatched
    assert name == "batch" and args == (run.run_id, [1, 2, 3], True)
    assert runs.done_batches(run.run_id) == 0, "the re-dispatched batches are counted afresh"


def test_a_stalled_flip_and_a_stalled_rollback_are_each_re_driven(move_world, dispatched):
    swapping = a_run(move_world, state=RebuildState.SWAPPING.value)
    progress.clear(swapping.run_id)
    assert tenant_move_task._redrive(swapping) == "finalize_redispatched"
    swapping.state = RebuildState.ROLLING_BACK.value

    assert tenant_move_task._redrive(swapping) == "rollback_redispatched"
    assert [name for name, _ in dispatched] == ["finalize", "rollback"]


def test_a_batch_of_a_cancelled_or_superseded_move_stands_down(move_world, monkeypatch):
    world = move_world
    from app.services.search.tenant_move_queries import FileStanding

    loaded: list = []

    def load(ids):
        loaded.append(ids)
        return []

    monkeypatch.setattr(tenant_move_task, "_load_by_ids", load)
    world.db.files["f1"] = FileStanding(1, True, ORG)
    run = a_run(world, total_batches=1)

    progress.request_stop(run.run_id)
    assert tenant_move_task.tenant_move_batch_task(run.run_id, [1])["status"] == "stood_down"
    assert tenant_move_task.tenant_move_batch_task("unknown-run", [1])["status"] == "stood_down"
    assert loaded == [], "a stood-down batch reads and writes nothing"


def test_a_re_dispatched_batch_skips_the_files_the_target_already_holds(move_world, monkeypatch):
    world = move_world
    indexed: list[str] = []
    run = a_run(world, total_batches=5)
    monkeypatch.setattr(
        tenant_move_task, "_load_by_ids", lambda ids: [("held", {"x": 1}), ("missing", {"x": 2})]
    )
    monkeypatch.setattr(tenant_move_task, "_present_files", lambda index, org, uuids: {"held"})
    monkeypatch.setattr(
        tenant_move_task, "_index_metadata", lambda t, file_uuid, m: indexed.append(file_uuid)
    )

    result = tenant_move_task.tenant_move_batch_task(run.run_id, [1, 2], True)

    assert indexed == ["missing"]
    assert result["status"] == "copied"
