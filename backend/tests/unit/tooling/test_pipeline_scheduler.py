"""scripts/pipeline/scheduler.py: DAG order, exclusive resources, GPU slots and the host gates.

Every leg here is a real ``bash -c`` with a short ``sleep``; the assertions read the start and
end times the scheduler recorded, so an overlap the pool should have prevented shows as one.
"""

from __future__ import annotations

import asyncio
import itertools
import os
from pathlib import Path
from typing import Any

from tests.unit.tooling._pipeline_pkg import load
from tests.unit.tooling._pipeline_pkg import write_table

model = load("model")
runner = load("runner")
scheduler = load("scheduler")
V = model.Verdict


def _toml(value: Any) -> str:
    if isinstance(value, list):
        return "[" + ", ".join(f'"{x}"' for x in value) + "]"
    return f'"{value}"' if isinstance(value, str) else str(value).lower()


def _leg(leg_id: str, command: str = "sleep 0.3", **extra: Any) -> str:
    fields: dict[str, Any] = {"modes": ["check"], "expected_s": 1, "timeout_s": 30, **extra}
    lines = [f'id = "{leg_id}"', f"command = '{command}'"]
    lines += [f"{key} = {_toml(value)}" for key, value in fields.items()]
    return "\n[[leg]]\n" + "\n".join(lines) + "\n"


def _run(
    tmp_path: Path,
    legs: str,
    *,
    gpu: dict[str, int] | None = None,
    coord_dir: Path | None = None,
    **ctx: Any,
) -> dict[str, Any]:
    table = model.load(write_table(tmp_path / "legs.toml", legs))
    context = scheduler.RunContext(
        out=tmp_path / "out",
        values={"version": "0.0.0", "head": "h"},
        env=dict(os.environ),
        commit="h",
        clean=True,
        gate_poll_s=0.05,
        **ctx,
    )
    pool = scheduler.ResourcePool(table.tracks, gpu or {"1": 1})
    sched = scheduler.Scheduler(
        table, list(table.legs), pool, context, coord=scheduler.HostCoord(coord_dir)
    )
    return {r.leg: r for r in asyncio.run(sched.run())}


def _overlap(a: Any, b: Any) -> bool:
    return bool(a.start < b.end and b.start < a.end)


def test_dependencies_start_only_after_their_dependency_ended(tmp_path: Path) -> None:
    legs = _leg("a") + _leg("b", deps=["a"]) + _leg("c", deps=["b"]) + _leg("free")
    got = _run(tmp_path, legs)
    assert {r.verdict for r in got.values()} == {V.PASS}
    assert got["b"].start >= got["a"].end
    assert got["c"].start >= got["b"].end
    assert _overlap(got["a"], got["free"]), "an independent leg should run beside the chain"


def test_a_red_dependency_leaves_its_dependents_not_run(tmp_path: Path) -> None:
    got = _run(tmp_path, _leg("a", "exit 1") + _leg("b", deps=["a"]))
    assert got["a"].verdict == V.FAIL
    assert got["b"].verdict == V.NOT_RUN
    assert "dependency not green: a FAIL" in got["b"].note


def test_legs_holding_one_stock_never_overlap(tmp_path: Path) -> None:
    legs = "".join(_leg(f"s{i}", resources=["stock"]) for i in range(3)) + _leg("other")
    got = _run(tmp_path, legs)
    stock = [got[f"s{i}"] for i in range(3)]
    for a, b in itertools.combinations(stock, 2):
        assert not _overlap(a, b), f"{a.leg} and {b.leg} both held stock"
    assert any(_overlap(s, got["other"]) for s in stock)


def _most_at_once(results: list[Any]) -> int:
    edges = sorted([(r.start, 1) for r in results] + [(r.end, -1) for r in results])
    now = peak = 0
    for _, step in edges:
        now += step
        peak = max(peak, now)
    return peak


def test_gpu_legs_never_exceed_the_slots(tmp_path: Path) -> None:
    legs = "".join(_leg(f"g{i}", resources=["gpu"]) for i in range(5))
    got = _run(tmp_path, legs, gpu={"1": 2})
    assert {r.verdict for r in got.values()} == {V.PASS}
    assert _most_at_once(list(got.values())) == 2


def test_a_two_card_leg_on_one_booked_card_is_not_run(tmp_path: Path) -> None:
    got = _run(tmp_path, _leg("pair", resources=["gpu2"]), gpu={"1": 3})
    assert got["pair"].verdict == V.NOT_RUN
    assert "1 card(s) booked" in got["pair"].note


def test_a_pending_leg_is_reported_not_run(tmp_path: Path) -> None:
    got = _run(tmp_path, _leg("p", pending="no fresh stack yet"))
    assert got["p"].verdict == V.NOT_RUN
    assert got["p"].note == "no fresh stack yet"


def test_the_browser_load_gate_blocks_after_its_bounded_wait(tmp_path: Path) -> None:
    got = _run(
        tmp_path,
        _leg("e2e", resources=["browser"]) + _leg("unit"),
        load1=lambda: 45.0,
        gate_max_wait_s=0.3,
    )
    assert got["e2e"].verdict == V.BLOCKED
    assert "load gate: 1-min load 45.0 >= 40" in got["e2e"].note
    assert got["unit"].verdict == V.PASS


def test_a_browser_leg_posts_no_overlap_while_it_runs(tmp_path: Path) -> None:
    coord = tmp_path / "coord"
    coord.mkdir()
    (coord / "overlap.owner").write_text("OP something cores=8\n")
    seen = tmp_path / "seen"
    got = _run(
        tmp_path,
        _leg("e2e", f"cat {coord}/overlap.owner > {seen}", resources=["browser"]),
        coord_dir=coord,
        load1=lambda: 1.0,
    )
    assert got["e2e"].verdict == V.PASS
    assert "NO-OVERLAP OT e2e until " in seen.read_text()
    assert (coord / "overlap.owner").read_text() == "OP something cores=8\n"


def test_heavy_legs_wait_while_another_project_posts_no_overlap(tmp_path: Path) -> None:
    coord = tmp_path / "coord"
    coord.mkdir()
    (coord / "overlap.owner").write_text("NO-OVERLAP OP e2e until 2099-01-01T00:00:00Z\n")
    got = _run(
        tmp_path,
        _leg("heavy", cpu=4, resources=["gpu"]) + _leg("light"),
        coord_dir=coord,
        gate_max_wait_s=0.3,
    )
    assert got["heavy"].verdict == V.BLOCKED
    assert "held: NO-OVERLAP OP e2e" in got["heavy"].note
    assert got["light"].verdict == V.PASS


def test_wide_legs_are_held_while_a_browser_phase_runs(tmp_path: Path) -> None:
    tracks = '[tracks]\nA = { cores = "0-15", pin = false }\n'
    legs = _leg("e2e", "sleep 0.6", resources=["browser"], expected_s=5)
    legs += _leg("wide", cpu=9)
    table = model.load(write_table(tmp_path / "legs.toml", legs, tracks))
    ctx = scheduler.RunContext(
        tmp_path / "out",
        {"version": "0", "head": "h"},
        dict(os.environ),
        "h",
        True,
        gate_poll_s=0.05,
        load1=lambda: 1.0,
    )
    pool = scheduler.ResourcePool(table.tracks, {"1": 1})
    got = {
        r.leg: r for r in asyncio.run(scheduler.Scheduler(table, list(table.legs), pool, ctx).run())
    }
    assert got["wide"].start >= got["e2e"].end


def test_a_changed_checkout_fails_the_leg_and_stops_the_run(tmp_path: Path) -> None:
    legs = _leg("a") + _leg("b", deps=["a"])
    got = _run(tmp_path, legs, checkout=lambda: "HEAD moved from aaa to bbb")
    assert got["a"].verdict == V.FAIL
    assert "the checkout changed while it ran (HEAD moved" in got["a"].note
    assert got["b"].verdict == V.NOT_RUN


def test_an_interrupt_stops_running_legs_with_sigterm_and_records_abort(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"
    table = model.load(
        write_table(
            tmp_path / "legs.toml",
            _leg("long", f"echo $$ > {pid_file}; exec sleep 30") + _leg("after", deps=["long"]),
        )
    )
    ctx = scheduler.RunContext(
        tmp_path / "out", {"version": "0", "head": "h"}, dict(os.environ), "h", True, grace_s=5
    )
    sched = scheduler.Scheduler(
        table, list(table.legs), scheduler.ResourcePool(table.tracks, {}), ctx
    )

    async def interrupt() -> None:
        task = asyncio.create_task(sched.run())
        for _ in range(100):
            await asyncio.sleep(0.05)
            if pid_file.exists():
                break
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(interrupt())
    assert sched.results["long"].verdict == V.ABORT
    assert sched.results["after"].verdict == V.NOT_RUN
    pid = int(pid_file.read_text())
    assert (
        not Path(f"/proc/{pid}").exists()
        or "zombie" in Path(f"/proc/{pid}/status").read_text().lower()
    )
    rows = (tmp_path / "out" / "timeline.tsv").read_text().splitlines()
    assert rows[0].split("\t") == list(runner.TIMELINE_COLUMNS)
    assert {r.split("\t")[0] for r in rows[1:]} == {"long", "after"}


def test_a_group_passes_only_when_every_shard_passed(tmp_path: Path) -> None:
    tracks = '[tracks]\nA = { cores = "0-15", pin = false }\n'
    group = '\n[[leg]]\nid = "g"\ngroup = "pre-push"\nmodes = ["check"]\nexpected_s = 1\ntimeout_s = 1\n'
    table = model.load(write_table(tmp_path / "legs.toml", group, tracks))
    shards = list(table.legs["g"].deps)
    # Replace the real hook commands: this checks the group rule, not the hooks.
    legs = {
        k: (v if k == "g" else model.Leg(k, "", "true", ("check",), 10, 1))
        for k, v in table.legs.items()
    }
    legs[shards[-1]] = model.Leg(shards[-1], "", "exit 1", ("check",), 10, 1)
    table = model.Table(legs, table.tracks)
    ctx = scheduler.RunContext(
        tmp_path / "out", {"version": "0", "head": "h"}, dict(os.environ), "h", True
    )
    sched = scheduler.Scheduler(table, list(legs), scheduler.ResourcePool(table.tracks, {}), ctx)
    got = {r.leg: r for r in asyncio.run(sched.run())}
    assert got["g"].verdict == V.FAIL
    assert f"1 of {len(shards)} shards not green: {shards[-1]} FAIL" == got["g"].note
    assert got["g"].start <= min(got[s].start for s in shards)


def test_simulate_predicts_the_same_packing(tmp_path: Path) -> None:
    legs = _leg("a", resources=["stock"]) + _leg("b", resources=["stock"]) + _leg("c", deps=["a"])
    table = model.load(write_table(tmp_path / "legs.toml", legs))
    rows = {
        r[0]: r
        for r in scheduler.simulate(
            table, list(table.legs), scheduler.ResourcePool(table.tracks, {})
        )
    }
    assert rows["a"][1:3] == (0, 1)
    assert rows["b"][1] == 1, "two stock legs must not be predicted side by side"
    assert rows["c"][1] == 1


def test_a_group_with_no_shard_fails(tmp_path: Path) -> None:
    group = model.Leg("g", "", "", ("check",), 1, 1, group="pre-push")
    table = model.Table({"g": group}, {})
    ctx = scheduler.RunContext(
        tmp_path / "out", {"version": "0", "head": "h"}, dict(os.environ), "h", True
    )
    sched = scheduler.Scheduler(table, ["g"], scheduler.ResourcePool({}, {}), ctx)
    got = {r.leg: r for r in asyncio.run(sched.run())}
    assert got["g"].verdict == V.FAIL
    assert got["g"].note == "no shard ran"
