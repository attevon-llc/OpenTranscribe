"""The registered tenant-move tasks, called through their task objects (usage guard rows).

``test_tenant_move_resume.py`` covers the re-drive and the batch; this file calls the start,
finalize, rollback and hourly maintenance tasks themselves: the lock-busy skip, the refusal and
failure answers, the follow-up dispatch after a flip, and the retention-window retirement.
"""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from app.services.search import chunk_rebuild
from app.services.search import chunk_rebuild_run as runs
from app.services.search import tenant_move
from app.services.search import tenant_move_end
from app.services.search import tenant_move_progress as progress
from app.services.search.chunk_rebuild_run import RebuildConflictError
from app.services.search.chunk_rebuild_run import RebuildState
from app.tasks.search import tenant_move_task as task_module
from tests.unit.support._tenant_move_world import ORG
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
def sent(monkeypatch: pytest.MonkeyPatch):
    calls: list[tuple[str, str, dict]] = []

    def record(name: str, method: str):
        return lambda *a, **k: calls.append(
            (name, method, k if method == "apply_async" else {"args": a})
        )

    for name, attr in (
        ("batch", "tenant_move_batch_task"),
        ("finalize", "finalize_tenant_move_task"),
        ("rollback", "rollback_tenant_move_task"),
    ):
        task = getattr(task_module, attr)
        monkeypatch.setattr(task, "delay", record(name, "delay"))
        monkeypatch.setattr(task, "apply_async", record(name, "apply_async"))
    return calls


@pytest.mark.parametrize(
    "task",
    [
        lambda: task_module.start_tenant_move_task.run(ORG, "m", 1),
        lambda: task_module.finalize_tenant_move_task.run("move-1"),
        lambda: task_module.rollback_tenant_move_task.run("move-1"),
        lambda: task_module.maintain_tenant_moves_task.run(),
    ],
    ids=["start", "finalize", "rollback", "maintain"],
)
def test_every_leg_skips_when_the_index_structure_lock_is_busy(world, lock, sent, task):
    lock["acquired"] = False

    assert task() == {"status": "skipped", "reason": "index_structure_lock_busy"}
    assert sent == []


def test_start_dispatches_one_batch_message_per_page_of_completed_files(
    world, lock, sent, monkeypatch
):
    from app.services.search.tenant_move_queries import FileStanding

    for number in range(1, 4):
        world.db.files[f"f{number}"] = FileStanding(number, True, ORG)
    run = a_run(world, total_batches=0)
    monkeypatch.setattr("app.db.session_utils.session_scope", lambda: _null_session(), raising=True)
    monkeypatch.setattr(
        "app.services.search.space_admin.plan_move", lambda *a, **k: "request", raising=True
    )
    monkeypatch.setattr("app.services.search.space_admin.served_registry", dict)
    monkeypatch.setattr(tenant_move, "begin_move", lambda request: run)

    result = task_module.start_tenant_move_task.run(ORG, "m", 1)

    assert result == {"status": "dispatched", "run_id": run.run_id, "batches": 1}
    assert sent == [("batch", "delay", {"args": (run.run_id, [1, 2, 3], False)})]


def test_start_answers_refused_when_the_move_is_refused(world, lock, sent, monkeypatch):
    from app.services.search import space_admin

    monkeypatch.setattr("app.db.session_utils.session_scope", lambda: _null_session())
    monkeypatch.setattr(space_admin, "served_registry", dict)

    def refuse(*args, **kwargs):
        raise space_admin.MoveRefusedError("same_space")

    monkeypatch.setattr(space_admin, "plan_move", refuse)

    result = task_module.start_tenant_move_task.run(ORG, "m", 1)

    assert result["status"] == "refused"
    assert result["reason"] == space_admin.REFUSAL_TEXT["same_space"]
    assert sent == []


def test_finalize_ignores_a_run_that_is_not_building_or_swapping(world, lock, sent):
    run = a_run(world, state=RebuildState.SWAPPED.value)

    assert task_module.finalize_tenant_move_task.run(run.run_id) == {"status": "not_finalizable"}
    assert task_module.finalize_tenant_move_task.run("missing") == {"status": "not_finalizable"}


def test_finalize_schedules_the_post_flip_pass_after_the_grace(world, lock, sent, monkeypatch):
    run = a_run(world)
    monkeypatch.setattr(tenant_move, "finalize", lambda r, copier: "flipped")

    result = task_module.finalize_tenant_move_task.run(run.run_id)

    assert result == {"status": "flipped", "run_id": run.run_id}
    assert sent == [
        (
            "finalize",
            "apply_async",
            {"args": [run.run_id], "countdown": tenant_move.POST_FLIP_GRACE_SECONDS},
        )
    ]


def test_finalize_fails_the_move_when_verification_fails(world, lock, sent, monkeypatch):
    run = a_run(world)
    failed: list[tuple[str, str]] = []

    def boom(r, copier):
        raise chunk_rebuild.RebuildVerificationError("diverged")

    monkeypatch.setattr(tenant_move, "finalize", boom)
    monkeypatch.setattr(
        tenant_move, "fail", lambda r, sentence: failed.append((r.run_id, sentence))
    )

    result = task_module.finalize_tenant_move_task.run(run.run_id)

    assert result == {"status": "failed", "reason": "RebuildVerificationError"}
    assert failed == [(run.run_id, "The move failed verification.")]
    assert sent == []


def test_rollback_only_runs_for_a_run_that_is_rolling_back(world, lock, sent):
    run = a_run(world)  # BUILDING

    assert task_module.rollback_tenant_move_task.run(run.run_id) == {"status": "not_rolling_back"}


def test_rollback_schedules_cleanup_after_the_flip_and_fails_on_conflict(
    world, lock, sent, monkeypatch
):
    run = a_run(world, state=RebuildState.ROLLING_BACK.value)
    monkeypatch.setattr(tenant_move_end, "finalize_rollback", lambda r, copier: "flipped")

    assert task_module.rollback_tenant_move_task.run(run.run_id)["status"] == "flipped"
    assert sent[0][:2] == ("rollback", "apply_async")

    failures: list[str] = []

    def conflict(r, copier):
        raise RebuildConflictError("moved on")

    monkeypatch.setattr(tenant_move_end, "finalize_rollback", conflict)
    monkeypatch.setattr(tenant_move_end, "fail_rollback", lambda r, s: failures.append(s))

    assert task_module.rollback_tenant_move_task.run(run.run_id) == {
        "status": "failed",
        "reason": "RebuildConflictError",
    }
    assert failures == ["The rollback failed verification."]


def test_maintain_redrives_a_stalled_move_and_retires_a_finished_one_past_its_window(
    world, lock, sent, monkeypatch
):
    run = a_run(world, state=RebuildState.SWAPPING.value)
    progress.clear(run.run_id)
    finished = a_run(world, run_id="move-0", organization_id=None, state="swapped")
    world.db.swapped = [SimpleNamespace(run_id=finished.run_id)]
    retired: list[str] = []
    monkeypatch.setattr(tenant_move_end, "retention_over", lambda r, now: r.run_id == "move-0")
    monkeypatch.setattr(tenant_move_end, "retire_previous", lambda r: retired.append(r.run_id))

    result = task_module.maintain_tenant_moves_task.run()

    assert result == {"status": "ok", "redriven": "finalize_redispatched", "retired": ["move-0"]}
    assert retired == ["move-0"]
    assert [c[0] for c in sent] == ["finalize"]


def test_maintain_with_no_active_move_retires_nothing_and_redrives_nothing(world, lock, sent):
    assert runs.active_run() is None

    assert task_module.maintain_tenant_moves_task.run() == {
        "status": "ok",
        "redriven": None,
        "retired": [],
    }


@contextmanager
def _null_session():
    yield object()
