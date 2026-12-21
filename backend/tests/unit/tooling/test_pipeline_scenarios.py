"""scripts/pipeline/scenarios.py: the rehearsal's one leg per scenario, and its verdict leg.

The legs run as real ``bash -c sleep`` commands (the scheduler's own test pattern); only the
command text is swapped, so the order, the stock singleton and the verdict leg are the real ones.
"""

from __future__ import annotations

import asyncio
import dataclasses
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.unit.tooling._pipeline_pkg import PIPELINE
from tests.unit.tooling._pipeline_pkg import ROOT
from tests.unit.tooling._pipeline_pkg import load
from tests.unit.tooling._pipeline_pkg import write_table

model = load("model")
scenarios = load("scenarios")
scheduler = load("scheduler")
V = model.Verdict

IDS = ["D", "B-stock", "A-std", "A-tiny", "A-small", "B-v0.6.0", "C", "O", "H"]
SERIAL = """
[[leg]]
id = "rehearse-serial"
command = "true"
modes = ["round"]
cpu = 1
track = "A"
resources = ["stock", "gpu"]
expected_s = 1
timeout_s = 9
"""


def _table(tmp_path: Path) -> Any:
    return model.load(write_table(tmp_path / "legs.toml", SERIAL))


def _fast(table: Any, command: str) -> Any:
    legs = {
        k: dataclasses.replace(v, command=command, timeout_s=30, expected_s=1)
        for k, v in table.legs.items()
    }
    return model.Table(legs, table.tracks)


def test_the_real_scenario_ids_come_from_the_rehearsal_script() -> None:
    ids = scenarios.scenario_ids(ROOT)
    assert ids[0] == "D"
    assert {"B-stock", "A-std", "A-tiny", "A-small", "C", "H"} <= set(ids)
    assert all(" " not in i and "\t" not in i for i in ids)


def test_a_scenario_id_list_that_cannot_be_read_is_a_table_error(tmp_path: Path) -> None:
    with pytest.raises(model.TableError):
        scenarios.scenario_ids(tmp_path)


def test_a_std_waits_for_d_and_b_stock_and_resources_follow_the_brief(tmp_path: Path) -> None:
    table = scenarios.expand(_table(tmp_path), IDS)
    legs = table.legs
    assert set(legs["rh-A-std"].after) == {"rh-D", "rh-B-stock"}
    assert legs["rh-A-tiny"].after == ("rh-D",)
    assert legs["rh-A-tiny"].resources == ("ports:rh-a-tiny",), "it installs with --cpu"
    assert legs["rh-A-small"].resources == ("gpu", "ports:rh-a-small")
    assert legs["rh-B-v0.6.0"].resources == ("gpu", "ports:rh-b-1")
    assert legs["rh-C"].resources == ("ports:rh-c",)
    assert legs["rh-O"].resources == ("ports:rh-o",)
    assert legs["rh-O"].after == ("rh-D",)
    assert legs["rh-H"].resources == ("gpu:card",), "install-gpu.sh refuses a shared card"
    assert legs["rh-H"].after == ()
    for stock in ("rh-B-stock", "rh-A-std"):
        assert legs[stock].resources == ("stock", "gpu")
    assert legs["rh-A-std"].command == (
        'RELEASE_REHEARSE_SOURCE="${RELEASE_REHEARSE_SOURCE:-local}" '
        'OT_REHEARSE_STATE_DIR="$OT_PIPELINE_OUT/rehearse" scripts/release/65-rehearse.sh --scenario A-std {version}'
    )
    assert all(not legs[f"rh-{i}"].cacheable for i in IDS)
    assert not legs["rh-verdict"].cacheable


def test_the_serial_leg_is_dropped_unless_asked_for(tmp_path: Path) -> None:
    assert "rehearse-serial" not in scenarios.expand(_table(tmp_path), IDS).legs
    assert "rehearse-serial" in scenarios.expand(_table(tmp_path), IDS, keep_serial=True).legs


def _run(table: Any, tmp_path: Path) -> dict[str, Any]:
    ctx = scheduler.RunContext(
        out=tmp_path / "out",
        values={"version": "0.0.0", "head": "h"},
        env=dict(os.environ),
        commit="h",
        clean=True,
        gate_poll_s=0.05,
    )
    pool = scheduler.ResourcePool(table.tracks, {"1": 4})
    sched = scheduler.Scheduler(table, list(table.legs), pool, ctx, coord=scheduler.HostCoord(None))
    return {r.leg: r for r in asyncio.run(sched.run())}


def test_ordering_stock_exclusion_and_a_verdict_after_a_failed_scenario(tmp_path: Path) -> None:
    table = scenarios.expand(_table(tmp_path), IDS)
    failing = dataclasses.replace(table.legs["rh-A-tiny"], command="sleep 0.3; exit 1")
    table = _fast(table, "sleep 0.3")
    table = model.Table({**table.legs, "rh-A-tiny": failing}, table.tracks)
    got = _run(table, tmp_path)
    assert got["rh-A-tiny"].verdict == V.FAIL
    assert got["rh-A-std"].start >= max(got["rh-D"].end, got["rh-B-stock"].end)
    stock = [got["rh-B-stock"], got["rh-A-std"]]
    assert not (stock[0].start < stock[1].end and stock[1].start < stock[0].end)
    last = max(r.end for k, r in got.items() if k != "rh-verdict")
    assert got["rh-verdict"].start >= last
    assert got["rh-verdict"].verdict == V.PASS, "the verdict leg runs although a scenario failed"


def test_b_legs_wait_for_prewarm_from_only_when_the_table_has_it(tmp_path: Path) -> None:
    plain = scenarios.expand(_table(tmp_path), IDS)
    assert all(leg.deps == () for leg in plain.legs.values() if leg.id.startswith("rh-"))
    extra = SERIAL.replace("rehearse-serial", "prewarm-from").replace('"stock", "gpu"', "")
    table = model.load(write_table(tmp_path / "withwarm.toml", SERIAL + extra))
    legs = scenarios.expand(table, IDS).legs
    assert legs["rh-B-stock"].deps == ("prewarm-from",)
    assert legs["rh-B-v0.6.0"].deps == ("prewarm-from",)
    for other in ("rh-D", "rh-A-std", "rh-C", "rh-O", "rh-H"):
        assert legs[other].deps == (), other


def test_every_shipped_scenario_leg_waits_for_build_and_preflight() -> None:
    """D-012: a scenario that starts beside ``build`` rehearses whatever images the host held."""
    table = scenarios.expand(model.load(PIPELINE / "legs.toml"), IDS)
    rehearsal = [leg for key, leg in table.legs.items() if key.startswith("rh-")]
    assert len(rehearsal) == len(IDS) + 1
    for leg in rehearsal:
        assert {"build", "preflight"} <= set(leg.deps), leg.id
        assert ("prewarm-from" in leg.deps) == leg.id.startswith("rh-B-"), leg.id


def _source_mode_of(leg: Any, tmp_path: Path, **env: str) -> str:
    """Run the leg's real command line with a stub 65-rehearse.sh that prints the source mode."""
    stub = tmp_path / "scripts" / "release" / "65-rehearse.sh"
    stub.parent.mkdir(parents=True, exist_ok=True)
    stub.write_text('#!/bin/bash\necho "source=${RELEASE_REHEARSE_SOURCE:-unset}"\n')
    stub.chmod(0o755)
    base = {k: v for k, v in os.environ.items() if k != "RELEASE_REHEARSE_SOURCE"}
    done = subprocess.run(
        ["bash", "-c", leg.expand({"version": "0.0.0", "head": "h"})],
        cwd=tmp_path,
        env={**base, "OT_PIPELINE_OUT": str(tmp_path), **env},
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return done.stdout.strip()


def test_scenario_legs_rehearse_the_local_commit_unless_the_operator_says_otherwise(
    tmp_path: Path,
) -> None:
    """Pre-review 2026-12-21 F3: the default `origin` source needs HEAD pushed, so with origin
    behind HEAD every A, B and C scenario of a round exited 3. A round rehearses the pinned local
    commit (--expect-head), so its scenario legs serve HEAD itself; an explicit operator choice wins."""
    legs = scenarios.expand(_table(tmp_path), IDS).legs
    for leg_key in ("rh-B-stock", "rh-A-std", "rh-C"):
        assert _source_mode_of(legs[leg_key], tmp_path) == "source=local", leg_key
    assert (
        _source_mode_of(legs["rh-B-stock"], tmp_path, RELEASE_REHEARSE_SOURCE="origin")
        == "source=origin"
    )


def test_the_verdict_is_recorded_through_release_sh_after_a_reset_of_its_row(
    tmp_path: Path,
) -> None:
    """Pre-review 2026-12-21 F4: rh-verdict called 65-rehearse.sh directly, so nothing wrote
    `.release/<v>/steps/rehearse` and a failed row from 2026-12-02 made 70-tag refuse. The verdict
    now runs through release.sh (run_stage writes the row at HEAD), and `rehearse-reset` clears that one
    row at the start of the round, so no earlier row can stand in for this round's verdict."""
    legs = scenarios.expand(_table(tmp_path), IDS).legs
    verdict = legs["rh-verdict"]
    assert verdict.command.endswith(
        "scripts/release/release.sh rehearse {version} --verdict-only"
    ), verdict.command
    assert "65-rehearse.sh" not in verdict.command
    reset = legs["rehearse-reset"]
    assert reset.command == "scripts/release/release.sh reset {version} --only rehearse --yes"
    assert reset.deps == () and reset.after == () and not reset.cacheable
    assert "rehearse-reset" in verdict.after
    got = _run(_fast(scenarios.expand(_table(tmp_path), IDS), "sleep 0.2"), tmp_path)
    assert got["rh-verdict"].start >= got["rehearse-reset"].end


def _shipped() -> Any:
    return scenarios.expand(model.load(PIPELINE / "legs.toml"), IDS)


def _takes_a_card(leg: Any) -> bool:
    return any(res.startswith("gpu") for res in leg.resources)


def test_every_shipped_scenario_waits_for_pki_and_the_cpu_only_ones_for_test() -> None:
    """A scenario stack going up or down is host network churn, which breaks a browser phase that
    runs beside it: PKI's browser phase runs alone first. A scenario that takes no card could start
    while `test` holds every GPU slot, so it waits for `test` too."""
    legs = _shipped().legs
    cpu_only = set()
    for key in (f"rh-{i}" for i in IDS):
        assert "3-pki" in legs[key].after, key
        assert ("test" in legs[key].after) == (not _takes_a_card(legs[key])), key
        if not _takes_a_card(legs[key]):
            cpu_only.add(key)
    assert cpu_only == {"rh-D", "rh-C", "rh-O", "rh-A-tiny"}
    for key in ("rehearse-reset", "rh-verdict"):
        assert not {"3-pki", "test"} & set(legs[key].after), key


def test_the_tiny_scenario_runs_on_cpu_so_it_may_hold_no_card() -> None:
    """``rh-A-tiny`` holds no GPU slot only because the rehearsal turns the GPU off for it."""
    script = (ROOT / "scripts" / "release" / "rehearse-scenarios.sh").read_text()
    assert '[[ "$id" == A-tiny ]] && export TEST_USE_GPU=false' in script


def test_the_shipped_round_runs_more_than_two_scenarios_at_once_and_h_beside_the_stock_chain() -> (
    None
):
    """Each scenario asks two cores of track D's ten (their work runs in containers), and H reads
    the live model cache, nothing A-std leaves: only its `gpu:card` keeps others off its card."""
    table = _shipped()
    assert {table.legs[f"rh-{i}"].cpu for i in IDS} == {2}
    pool = scheduler.ResourcePool(table.tracks, {"1": 1, "2": 3}, lazy_slots={"2": 1})
    ids = [leg.id for leg in table.in_mode("round")]
    rows = {r[0]: r for r in scheduler.simulate(table, ids, pool)}
    spans = [rows[f"rh-{i}"][1:3] for i in IDS]
    assert max(sum(a <= start < b for a, b in spans) for start, _ in spans) >= 4
    assert rows["rh-H"][1] < rows["rh-A-std"][2]
    assert rows["rh-D"][1] >= max(rows["test"][2], rows["3-pki"][2])
