"""scripts/pipeline/scheduler.py start order: the critical path first, the proof read late, own load.

Speed-up plan item 1: the release ``test`` leg is the longest chain of a run, so it must start the
moment its dependencies end. It may not wait for leg 1.1b (the frontend proof is read later, by
60-test.sh), it ranks ahead of short legs that are ready at the same time, and the browser load gate
counts only load our own legs do not cause.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from tests.unit.tooling._pipeline_pkg import PIPELINE
from tests.unit.tooling._pipeline_pkg import load
from tests.unit.tooling._pipeline_pkg import write_table

model = load("model")
scheduler = load("scheduler")
ownload = load("ownload")
V = model.Verdict

pytestmark = pytest.mark.unit

ONE_CORE = '[tracks]\nA = { cores = "0", pin = false }\n'


def _leg(leg_id: str, command: str = "true", **extra: Any) -> str:
    fields: dict[str, Any] = {"modes": ["check"], "expected_s": 1, "timeout_s": 3000, **extra}
    lines = [f'id = "{leg_id}"', f"command = '{command}'"]
    for key, value in fields.items():
        if isinstance(value, list):
            lines.append(f"{key} = [" + ", ".join(f'"{x}"' for x in value) + "]")
        elif isinstance(value, dict):
            lines.append(
                f"{key} = {{ " + ", ".join(f'{k} = "{v}"' for k, v in value.items()) + " }"
            )
        else:
            lines.append(f"{key} = " + (f'"{value}"' if isinstance(value, str) else str(value)))
    return "\n[[leg]]\n" + "\n".join(lines) + "\n"


def _run(tmp_path: Path, legs: str, tracks: str, ids: list[str] | None = None, **ctx: Any) -> Any:
    table = model.load(write_table(tmp_path / "legs.toml", legs, tracks))
    context = scheduler.RunContext(
        out=tmp_path / "out",
        values={"version": "0.0.0", "head": "h"},
        env=dict(os.environ),
        commit="h",
        clean=True,
        gate_poll_s=0.05,
        **ctx,
    )
    pool = scheduler.ResourcePool(table.tracks, {"1": 1})
    sched = scheduler.Scheduler(table, ids or list(table.legs), pool, context)
    return {r.leg: r for r in asyncio.run(sched.run())}


def test_a_leg_with_a_long_chain_behind_it_starts_before_a_longer_leg_with_none(
    tmp_path: Path,
) -> None:
    """Longest-leg-first would start ``short`` (10 s) and delay the chain ``head`` (5 s) -> ``tail``."""
    legs = (
        _leg("short", "sleep 0.3", expected_s=10)
        + _leg("head", "sleep 0.3", expected_s=5)
        + _leg("tail", "true", expected_s=900, deps=["head"])
    )
    got = _run(tmp_path, legs, ONE_CORE)
    assert got["head"].start < got["short"].start, "the critical path goes first"
    assert {r.verdict for r in got.values()} == {V.PASS}


def test_the_critical_path_counts_only_selected_legs(tmp_path: Path) -> None:
    """A dependent that is not part of this run cannot make its dependency urgent."""
    legs = (
        _leg("short", "sleep 0.3", expected_s=10)
        + _leg("head", "sleep 0.3", expected_s=5)
        + _leg("tail", "true", expected_s=900, deps=["head"])
    )
    got = _run(tmp_path, legs, ONE_CORE, ids=["short", "head"])
    assert got["short"].start < got["head"].start, "without tail, longest first as before"


def test_simulate_ranks_by_the_critical_path_too(tmp_path: Path) -> None:
    legs = (
        _leg("short", expected_s=10)
        + _leg("head", expected_s=5)
        + _leg("tail", expected_s=900, deps=["head"])
    )
    table = model.load(write_table(tmp_path / "legs.toml", legs, ONE_CORE))
    rows = {
        r[0]: r
        for r in scheduler.simulate(
            table, list(table.legs), scheduler.ResourcePool(table.tracks, {})
        )
    }
    assert rows["head"][1] == 0
    assert rows["short"][1] == 905, "after the whole chain, as it holds the one core"


def test_the_shipped_release_test_leg_does_not_wait_for_the_frontend_proof() -> None:
    """Item 1: ``test`` starts at build end; 60-test.sh waits for leg 1.1b where it reads the proof."""
    table = model.load(PIPELINE / "legs.toml")
    leg = table.legs["test"]
    assert leg.proof_env == {"OT_FRONTEND_PROVEN_BY": "1.1b"}
    assert "1.1b" not in leg.order_deps
    assert "build" in leg.deps


def test_the_release_test_leg_starts_after_the_backend_unit_suite() -> None:
    """Pre-review 2026-12-21 F8: a leg above 8 cores waits while a browser leg runs, at most 30 min,
    then is BLOCKED. ``plan round`` started 1.2 (16 cores) only 70 s before ``test`` (a 2-hour
    browser leg), so a fast build would hold 1.2 behind it and BLOCK it. Ordered after 1.2, ``test``
    can never hold it: measured +201 s on the predicted round (11054 to 11255 s), as 1.2's longer
    chain now starts it at t=0."""
    table = model.load(PIPELINE / "legs.toml")
    assert "1.2" in table.legs["test"].after
    rows = {
        r[0]: r
        for r in scheduler.simulate(
            table,
            [x.id for x in table.in_mode("prep")],
            scheduler.ResourcePool(table.tracks, {"1": 1, "2": 3}, lazy_slots={"2": 1}),
        )
    }
    assert rows["test"][1] >= rows["1.2"][2]


def test_the_shipped_smoke_and_dev_image_legs_wait_their_turn() -> None:
    """2d's stack churns the host network beside `test`'s browser phases; the non-root dev image
    check took the docker-build singleton ahead of the release build."""
    legs = model.load(PIPELINE / "legs.toml").legs
    assert legs["2d"].after == ("test",)
    assert legs["frontend-dev-nonroot"].after == ("build",)


def _env_dump(tmp_path: Path, **extra: Any) -> tuple[Any, Path]:
    dump = tmp_path / "env.txt"
    command = f'printf %s "${{PROOF:-unset}}" > {dump}'
    legs = _leg("proof", "sleep 0.4", expected_s=1) + _leg(
        "reader",
        command,
        proof_env={"PROOF": "proof"},
        **extra,
    )
    return legs, dump


def test_a_proof_leg_still_running_gets_its_status_file_handed_over(tmp_path: Path) -> None:
    """The proof leg is in this run but has not ended: the leg is told where its row will appear."""
    legs, dump = _env_dump(tmp_path)
    got = _run(tmp_path, legs, '[tracks]\nA = { cores = "0-3", pin = false }\n')
    assert got["reader"].verdict == V.PASS
    assert dump.read_text() == str(tmp_path / "out" / "status.tsv")
    assert got["reader"].start < got["proof"].end, "the reader did not wait for the proof"


def test_a_proof_leg_outside_the_run_hands_over_nothing(tmp_path: Path) -> None:
    """With the proof leg not selected its row never appears: the leg must run its own check."""
    legs, dump = _env_dump(tmp_path)
    got = _run(tmp_path, legs, ONE_CORE, ids=["reader"])
    assert got["reader"].verdict == V.PASS
    assert dump.read_text() == "unset"


def test_a_proof_leg_that_failed_hands_over_nothing(tmp_path: Path) -> None:
    dump = tmp_path / "env.txt"
    legs = _leg("proof", "exit 1") + _leg(
        "reader",
        f'printf %s "${{PROOF:-unset}}" > {dump}',
        after=["proof"],
        proof_env={"PROOF": "proof"},
    )
    got = _run(tmp_path, legs, ONE_CORE)
    assert got["proof"].verdict == V.FAIL and got["reader"].verdict == V.PASS
    assert dump.read_text() == "unset"


def test_a_leg_ordered_after_its_proof_keeps_the_old_hand_over(tmp_path: Path) -> None:
    """``verify`` is ordered after its proof legs: they are always done when it starts."""
    dump = tmp_path / "env.txt"
    legs = _leg("proof", "true") + _leg(
        "reader",
        f'printf %s "${{PROOF:-unset}}" > {dump}',
        after=["proof"],
        proof_env={"PROOF": "proof"},
    )
    got = _run(tmp_path, legs, ONE_CORE)
    assert got["reader"].verdict == V.PASS
    assert dump.read_text() == str(tmp_path / "out" / "status.tsv")


def test_the_browser_load_gate_ignores_the_load_our_own_legs_cause(tmp_path: Path) -> None:
    legs = _leg("e2e", resources=["browser"])
    tracks = '[tracks]\nA = { cores = "0-3", pin = false }\n'
    own = _run(tmp_path, legs, tracks, load1=lambda: 60.0, own_load=lambda: 30.0)
    assert own["e2e"].verdict == V.PASS, "60 - 30 = 30 foreign tasks, under the gate of 40"


def test_the_browser_load_gate_still_holds_on_foreign_load(tmp_path: Path) -> None:
    legs = _leg("e2e", resources=["browser"])
    tracks = '[tracks]\nA = { cores = "0-3", pin = false }\n'
    got = _run(
        tmp_path,
        legs,
        tracks,
        load1=lambda: 60.0,
        own_load=lambda: 5.0,
        gate_max_wait_s=0.3,
    )
    assert got["e2e"].verdict == V.BLOCKED
    assert "load gate: 1-min load 55.0 >= 40" in got["e2e"].note
    assert "60.0 in all, 5.0 from our own legs" in got["e2e"].note


def _spin(session: bool) -> subprocess.Popen[bytes]:
    return subprocess.Popen([sys.executable, "-c", "while True: pass"], start_new_session=session)


def _wait_for(check: Any, seconds: float = 10.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.05)
    return False


def test_own_load_counts_runnable_tasks_of_the_sessions_our_children_lead() -> None:
    """A busy child in its own session is ours; a busy process in the test's session is not."""
    ours = _spin(True)
    foreign = _spin(False)
    try:
        sessions = ownload.child_sessions(os.getpid())
        assert ours.pid in sessions, "a leg is a child that leads its own session"
        assert foreign.pid not in sessions
        assert _wait_for(lambda: ownload.runnable_in_sessions({ours.pid}) >= 1)
        assert ownload.runnable_in_sessions({foreign.pid}) == 0, "nothing runs in its own session"
        assert ownload.runnable_in_sessions(set()) == 0
    finally:
        ours.terminate()
        foreign.terminate()
        ours.wait()
        foreign.wait()


def test_own_load_of_an_idle_session_is_zero() -> None:
    idle = subprocess.Popen(["sleep", "30"], start_new_session=True)
    try:
        stat = Path(f"/proc/{idle.pid}/stat")
        assert _wait_for(lambda: stat.read_text().rpartition(")")[2].split()[0] == "S")
        assert ownload.runnable_in_sessions({idle.pid}) == 0, "a sleeping leg adds no load"
    finally:
        idle.terminate()
        idle.wait()
