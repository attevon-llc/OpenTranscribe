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

import pytest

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
    lazy: dict[str, int] | None = None,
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
    pool = scheduler.ResourcePool(table.tracks, gpu or {"1": 1}, lazy_slots=lazy)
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
    """``gpu:2`` asks two distinct cards; one booked card never fits it, whatever its slots."""
    got = _run(tmp_path, _leg("pair", resources=["gpu:2"]), gpu={"1": 1})
    assert got["pair"].verdict == V.NOT_RUN
    assert "needs 2 distinct GPU card(s); 1 card(s) booked" in got["pair"].note


def test_a_two_card_leg_is_never_placed_on_two_slots_of_one_card(tmp_path: Path) -> None:
    """D-013: an A6000 gives three slots, and two of them are still one card."""
    got = _run(tmp_path, _leg("pair", resources=["gpu:2"]), gpu={"1": 3})
    assert got["pair"].verdict == V.NOT_RUN
    assert "needs 2 distinct GPU card(s); 1 card(s) booked" in got["pair"].note


def _env_of(tmp_path: Path, name: str, *names: str) -> list[str]:
    return (tmp_path / f"{name}.env").read_text().rstrip("\n").split("|")[: len(names)]


def _dump(name: str, tmp_path: Path, *names: str) -> str:
    return 'echo "' + "|".join(f"${v}" for v in names) + f'" > {tmp_path}/{name}.env'


SHARD_VARS = (
    "OT_TEST_SHARDS",
    "OT_TEST_SHARD_CARDS",
    "OT_TEST_DURATIONS_DIR",
    "OT_TEST_SHARD_KINDS",
)


def test_gpu_n_takes_one_slot_on_each_of_n_distinct_cards(tmp_path: Path) -> None:
    leg = _leg("pair", _dump("pair", tmp_path, "OT_PIPELINE_GPU_CARDS"), resources=["gpu:2"])
    got = _run(tmp_path, leg, gpu={"1": 1, "2": 3})
    assert got["pair"].verdict == V.PASS
    assert sorted(_env_of(tmp_path, "pair", "OT_PIPELINE_GPU_CARDS")[0].split()) == ["1", "2"]
    gpus = sorted(r for r in got["pair"].resources.split() if r.startswith("gpu"))
    assert gpus == ["gpu:1", "gpu:2"]


def _sharded(
    tmp_path: Path, gpu: dict[str, int], lazy: dict[str, int] | None = None
) -> tuple[Any, list[str]]:
    leg = _leg(
        "test",
        _dump("test", tmp_path, *SHARD_VARS),
        resources=["gpu:shards", "ports:test-1"],
    )
    got = _run(tmp_path, leg, gpu=gpu, lazy=lazy)
    return got["test"], _env_of(tmp_path, "test", *SHARD_VARS)


def test_the_sharded_leg_takes_four_slots_when_four_exist(tmp_path: Path) -> None:
    result, (shards, cards, durations, kinds) = _sharded(tmp_path, {"1": 1, "2": 3})
    assert result.verdict == V.PASS
    assert shards == "4"
    assert sorted(cards.split()) == ["1", "2", "2", "2"]
    assert kinds == "own own own own", "a pool with no lazy slot grants only own slots"
    assert durations == ".test-matrix/durations"
    assert {f"ports:test-{i}" for i in range(1, 5)} <= set(result.resources.split())


def test_the_sharded_leg_takes_the_lazy_slot_last_and_names_it(tmp_path: Path) -> None:
    """Owner decision 2026-12-20: GPU 2's third stack runs the lazy profile; the grant says which."""
    result, (shards, cards, _, kinds) = _sharded(tmp_path, {"1": 1, "2": 3}, {"2": 1})
    assert (result.verdict, shards) == (V.PASS, "4")
    assert cards.split() == ["2", "2", "1", "2"]
    assert kinds.split() == ["own", "own", "own", "lazy"]


def test_the_sharded_leg_takes_two_then_one_and_never_more_than_the_pool(
    tmp_path: Path,
) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    result, (shards, cards, _, _) = _sharded(tmp_path / "a", {"1": 1, "2": 2})
    assert (result.verdict, shards, len(cards.split())) == (V.PASS, "2", 2)
    result, (shards, cards, _, _) = _sharded(tmp_path / "b", {"1": 1})
    assert (result.verdict, shards, cards) == (V.PASS, "1", "1")
    assert "ports:test-2" not in result.resources


def test_every_leg_gets_the_run_id_its_artefact_dir_and_its_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = (
        "OT_PIPELINE_RUN_ID",
        "OT_ARTIFACTS_DIR",
        "CUDA_DEVICE_ORDER",
        "TEST_GPU_DEVICE_ID",
        "GPU_DEVICE_ID",
        "OT_PIPELINE_GPU_CARDS",
    )
    # The gate forwards the stack's own card variables into its container; a leg that asks for
    # no card must show the scheduler gave it none, not the ambient ones.
    for ambient in ("TEST_GPU_DEVICE_ID", "GPU_DEVICE_ID", "OT_PIPELINE_GPU_CARDS"):
        monkeypatch.delenv(ambient, raising=False)
    legs = _leg("one", _dump("one", tmp_path, *names), resources=["gpu"])
    legs += _leg("cpu", _dump("cpu", tmp_path, *names))
    got = _run(tmp_path, legs, gpu={"2": 1})
    assert {r.verdict for r in got.values()} == {V.PASS}
    one, cpu = _env_of(tmp_path, "one", *names), _env_of(tmp_path, "cpu", *names)
    assert one[0] == cpu[0] and one[0].startswith("otp-")
    out = tmp_path / "out"
    assert one[1] == str(out / "artifacts" / "one")
    assert cpu[1] == str(out / "artifacts" / "cpu")
    assert one[2] == cpu[2] == "PCI_BUS_ID"
    assert one[3:] == ["2", "2", "2"]
    assert cpu[3:] == ["", "", ""]


def test_an_after_leg_runs_after_its_leg_whatever_the_verdict(tmp_path: Path) -> None:
    legs = _leg("a", "sleep 0.3; exit 1") + _leg("b", "true", after=["a"])
    got = _run(tmp_path, legs)
    assert got["a"].verdict == V.FAIL
    assert got["b"].verdict == V.PASS
    assert got["b"].start >= got["a"].end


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


cli = load("cli")
GPUS = "0, GPU-a, 49140\n1, GPU-b, 12288\n2, GPU-c, 49140\n"


def _pool(env: dict[str, str], apps: str = "") -> Any:
    return cli.gpu_pool({}, env, lambda: (GPUS, apps))


def test_the_gpu_pool_defaults_to_cards_1_and_2_never_gpu_0() -> None:
    pool = _pool({})
    # Each card's slot is what an engine on it commits: one on the 12 GB card, two pinned and one
    # lazy on the A6000 (scripts/lib/gpu_slots.py header).
    assert pool.gpu_total == {"1": 1, "2": 3}
    assert pool.lazy_total == {"1": 0, "2": 1}
    assert pool.uuids == {"1": "GPU-b", "2": "GPU-c"}
    assert pool.env["OT_GPU_BOOKED"] == "1,2"


@pytest.mark.parametrize("booked", ["1", "2", "1,2"])
def test_the_pool_exports_no_engine_vram_budget(booked: str) -> None:
    """2026-12-20: one budget for every stack was over the 3080 Ti's total or under the A6000's need.

    Unset, each engine takes its card's profile budget and its governor takes what the other
    stacks on the card hold off it (engine/crates/ot-engine-gpu/src/governor.rs).
    """
    pool = _pool({"OT_GPU_BOOKED": booked})
    assert "OT_ENGINE__GPU__VRAM_BUDGET_MB" not in pool.env
    assert "OT_ENGINE_SLOT_MIB" not in pool.env, "per-card defaults: nothing to pass on"
    assert _pool({"OT_ENGINE_SLOT_MIB": "6144"}).env["OT_ENGINE_SLOT_MIB"] == "6144"


def _test_leg_grant(tmp_path: Path, apps: str = "") -> Any:
    table = model.load(
        write_table(tmp_path / "legs.toml", _leg("test", resources=["gpu:shards", "ports:test-1"]))
    )
    pool = cli.gpu_pool(table.tracks, {}, lambda: (GPUS, apps))
    return pool.try_acquire(table.legs["test"])


def test_this_hosts_cards_run_the_release_test_as_four_shards(tmp_path: Path) -> None:
    """GPU 1 holds one stack and GPU 2 two pinned and one lazy: 4 slots, so 4 shards.

    The A6000's pinned profile stays in the test leg: its two own slots carry shards 1 and 2.
    """
    grant = _test_leg_grant(tmp_path)
    assert grant is not None
    assert grant.cards == ("2", "2", "1", "2")
    assert grant.kinds == ("own", "own", "own", "lazy")
    env = runner.leg_env({}, "test", tmp_path, "otp-x", grant.cards, {}, 4, grant.kinds)
    assert env["OT_TEST_SHARD_CARDS"] == "2 2 1 2"
    assert env["OT_TEST_SHARD_KINDS"] == "own own own lazy"


def test_three_slots_fall_back_to_two_shards_that_carry_every_test(tmp_path: Path) -> None:
    """16000 MiB of foreign use on GPU 2 leaves one pinned and one lazy slot: 3 in all, so k=2."""
    grant = _test_leg_grant(tmp_path, "GPU-c, 77, 16000\n")
    assert grant is not None
    assert grant.cards == ("1", "2") and grant.kinds == ("own", "own")


def test_a_one_slot_leg_never_takes_a_lazy_slot(tmp_path: Path) -> None:
    """A leg that is not sharded runs the card's own profile, so it needs an own slot."""
    table = model.load(write_table(tmp_path / "legs.toml", _leg("g", resources=["gpu"])))
    pool = scheduler.ResourcePool(table.tracks, {"2": 3}, lazy_slots={"2": 1})
    held = [pool.try_acquire(table.legs["g"]) for _ in range(3)]
    assert [g.cards if g else None for g in held] == [("2",), ("2",), None]
    assert pool.never_fits(table.legs["g"]) is None
    pool.release(held[0])
    again = pool.try_acquire(table.legs["g"])
    assert again is not None and again.kinds == ("own",)


def test_a_card_with_only_a_lazy_slot_never_fits_a_one_slot_leg(tmp_path: Path) -> None:
    table = model.load(write_table(tmp_path / "legs.toml", _leg("g", resources=["gpu"])))
    pool = scheduler.ResourcePool(table.tracks, {"2": 1}, lazy_slots={"2": 1})
    assert "own slot" in (pool.never_fits(table.legs["g"]) or "")


def test_the_gpu_pool_counts_foreign_use_and_refuses_gpu_0_without_a_relay() -> None:
    pool = _pool({"OT_GPU_BOOKED": "2"}, "GPU-c, 77, 30000\n")
    assert pool.gpu_total == {"2": 1}
    lib = cli._gpu_slots_lib()
    with pytest.raises(lib.CardRefusedError, match="OT_GPU0_RELAY_REF"):
        _pool({"OT_GPU_BOOKED": "0,1"})
    assert _pool({"OT_GPU_BOOKED": "0", "OT_GPU0_RELAY_REF": "m-1"}).gpu_total == {"0": 3}


def test_gpu_pool_slots_override_wins_and_one_card_legs_get_the_helm_uuid(tmp_path: Path) -> None:
    assert _pool({"OT_PIPELINE_GPU_SLOTS": "1:2,2:1"}).gpu_total == {"1": 2, "2": 1}
    planned = _pool({"OT_PIPELINE_GPU_SLOTS": "1:1,2:2+1"})
    assert (planned.gpu_total, planned.lazy_total) == ({"1": 1, "2": 3}, {"1": 0, "2": 1})
    env = runner.leg_env({}, "rehearse", tmp_path, "otp-x", ("2",), {"2": "GPU-c"}, 0)
    assert env["OT_HELM_GPU_UUID"] == "GPU-c"
    assert "OT_TEST_SHARDS" not in env


def test_a_whole_card_leg_takes_every_slot_of_one_card_and_one_slot_of_another(
    tmp_path: Path,
) -> None:
    """D-015: vLLM takes 0.85 of its card, so the LLM leg must hold every slot of that card."""
    table = model.load(write_table(tmp_path / "legs.toml", _leg("llm", resources=["gpu:card+1"])))
    leg = table.legs["llm"]
    pool = scheduler.ResourcePool(table.tracks, {"1": 1, "2": 3}, lazy_slots={"2": 1})
    grant = pool.try_acquire(leg)
    assert grant is not None
    assert grant.cards == ("1", "2", "2", "2"), "the one-slot card first, then the whole card"
    assert grant.kinds == ("own", "own", "own", "lazy"), "the whole card includes its lazy slot"
    other = model.Leg("g", "", "true", ("check",), 10, 1, resources=("gpu",))
    assert pool.try_acquire(other) is None, "no slot of either card is left for another leg"
    env = runner.leg_env({}, "llm", tmp_path, "otp-x", grant.cards, {}, 0)
    assert env["OT_PIPELINE_GPU_CARDS"] == "1 2"
    pool = scheduler.ResourcePool(table.tracks, {"1": 2, "2": 3})
    busy = pool.try_acquire(other)
    assert busy is not None and busy.cards == ("2",)
    grant = pool.try_acquire(leg)
    assert grant is not None
    assert grant.cards == ("2", "1", "1"), "a card with a slot in use is never the whole card"


def test_a_whole_card_leg_on_one_booked_card_is_not_run(tmp_path: Path) -> None:
    got = _run(tmp_path, _leg("llm", resources=["gpu:card+1"]), gpu={"1": 3})
    assert got["llm"].verdict == V.NOT_RUN
    assert "a whole GPU card plus one slot on another card; 1 card(s) booked" in got["llm"].note


def test_a_one_card_leg_holds_every_slot_of_the_smallest_wholly_free_card(tmp_path: Path) -> None:
    """Pre-review 2026-12-21 F6: Scenario H's install-gpu.sh refuses a card with any other compute
    process, but its leg held one slot of a shared card. `gpu:card` holds a whole card (its lazy
    slots included) and grants it alone, so the leg gets that card's UUID; the card with the fewest
    slots is taken first, so the fewest other legs wait."""
    table = model.load(write_table(tmp_path / "legs.toml", _leg("helm", resources=["gpu:card"])))
    leg = table.legs["helm"]
    other = model.Leg("g", "", "true", ("check",), 10, 1, resources=("gpu",))
    pool = scheduler.ResourcePool(table.tracks, {"1": 1, "2": 3}, lazy_slots={"2": 1})
    grant = pool.try_acquire(leg)
    assert grant is not None and grant.cards == ("1",), grant
    env = runner.leg_env({}, "rh-H", tmp_path, "otp-x", grant.cards, {"1": "GPU-b"}, 0)
    assert env["OT_HELM_GPU_UUID"] == "GPU-b"
    pool.release(grant)
    busy = pool.try_acquire(other)
    assert busy is not None and busy.cards == ("2",)
    grant = pool.try_acquire(leg)
    assert grant is not None and grant.cards == ("1",)
    assert pool.try_acquire(other) is not None, "an own slot of GPU 2 is still free"
    pool.release(grant)
    pool = scheduler.ResourcePool(table.tracks, {"2": 3}, lazy_slots={"2": 1})
    busy = pool.try_acquire(other)
    assert pool.try_acquire(leg) is None, "a card with a slot in use is never the whole card"
    pool.release(busy)
    grant = pool.try_acquire(leg)
    assert grant is not None
    assert grant.cards == ("2", "2", "2") and grant.kinds == ("own", "own", "lazy")
    env = runner.leg_env({}, "rh-H", tmp_path, "otp-x", grant.cards, {"2": "GPU-c"}, 0)
    assert env["OT_HELM_GPU_UUID"] == "GPU-c" and env["TEST_GPU_DEVICE_ID"] == "2"
    assert pool.try_acquire(other) is None, "no slot of the whole card is left for another leg"


def test_a_one_card_leg_with_no_booked_card_never_fits(tmp_path: Path) -> None:
    table = model.load(write_table(tmp_path / "legs.toml", _leg("helm", resources=["gpu:card"])))
    assert "a whole GPU card" in (
        scheduler.ResourcePool(table.tracks, {}).never_fits(table.legs["helm"]) or ""
    )
    assert scheduler.ResourcePool(table.tracks, {"1": 1}).never_fits(table.legs["helm"]) is None


_PINNED_AND_NOT = (
    '[tracks]\nA = { cores = "0-3", pin = true }\nD = { cores = "4-5", pin = false }\n'
)


def test_a_leg_with_no_track_takes_cores_of_a_pinned_track_only(tmp_path: Path) -> None:
    """Best fit alone put hook shards on the stack track, and the build then waited for them."""
    legs = _leg("loose") + _leg("wide", cpu=4, track="A") + _leg("stack", cpu=2, track="D")
    table = model.load(write_table(tmp_path / "legs.toml", legs, _PINNED_AND_NOT))
    pool = scheduler.ResourcePool(table.tracks, {})
    first = pool.try_acquire(table.legs["loose"])
    assert first is not None and first.track.name == "A"
    pool.release(first)
    assert pool.try_acquire(table.legs["wide"]) is not None
    assert pool.try_acquire(table.legs["loose"]) is None, "D is free but only its own legs use it"
    named = pool.try_acquire(table.legs["stack"])
    assert named is not None and named.track.name == "D"


def test_a_leg_with_no_track_that_fits_no_pinned_track_is_a_table_error(tmp_path: Path) -> None:
    """It would wait for cores it may never be given, for ever."""
    tracks = '[tracks]\nA = { cores = "0-1", pin = true }\nD = { cores = "2-9", pin = false }\n'
    with pytest.raises(model.TableError, match="cpu 4 fits no track"):
        model.load(write_table(tmp_path / "legs.toml", _leg("loose", cpu=4), tracks))
