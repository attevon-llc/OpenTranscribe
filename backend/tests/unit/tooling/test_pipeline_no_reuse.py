"""The final pair runs with ``--no-reuse``: every leg runs, none is reused, none is left not-run.

Speed-up plan section 6. Reuse is for iteration; the evidence for a release is a pair of runs where
nothing was borrowed from an earlier tree. A REUSED row in such a run is a defect, and a NOT-RUN
row means a leg proved nothing.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest

from tests.unit.tooling._pipeline_pkg import load
from tests.unit.tooling._pipeline_pkg import write_table

cli = load("cli")
durations = load("durations")
model = load("model")
runner = load("runner")
scheduler = load("scheduler")
store_mod = load("store")
V = model.Verdict

pytestmark = pytest.mark.unit

LEGS = """
[[leg]]
id = "a"
command = "true"
modes = ["prep"]
expected_s = 1
timeout_s = 30

[[leg]]
id = "b"
command = "true"
modes = ["prep"]
deps = ["a"]
expected_s = 1
timeout_s = 30
"""


class Backing:
    """A result cache that already holds a PASS for every key."""

    def lookup(self, key: str) -> dict[str, str]:
        return {"run_dir": f"/earlier/{key}"}


def _run(tmp_path: Path, *, reuse: bool) -> tuple[dict[str, Any], list[list[str]]]:
    table = model.load(write_table(tmp_path / "legs.toml", LEGS))
    out = tmp_path / "out"
    ctx = scheduler.RunContext(out, {"version": "0", "head": "h"}, dict(os.environ), "h", True)
    store = store_mod.CacheStore(
        tmp_path, Backing(), mode="prep", run_dir=out, version="0", reuse=reuse
    )
    # A fixed key per leg and no recording: there is no git tree to key in this scratch directory.
    store.key = lambda leg, command: f"key-{leg.id}"
    store.record = lambda key, result: None
    sched = scheduler.Scheduler(
        table, list(table.legs), scheduler.ResourcePool(table.tracks, {}), ctx, store=store
    )
    got = {r.leg: r for r in asyncio.run(sched.run())}
    rows = [ln.split("\t") for ln in (out / "timeline.tsv").read_text().splitlines()[1:]]
    return got, rows


def test_the_control_reuse_borrows_the_earlier_result(tmp_path: Path) -> None:
    got, rows = _run(tmp_path, reuse=True)
    assert {r.verdict for r in got.values()} == {V.REUSED}
    assert all(row[7] for row in rows), "every row names where it was borrowed from"


def test_a_no_reuse_timeline_has_no_reused_and_no_not_run_rows(tmp_path: Path) -> None:
    got, rows = _run(tmp_path, reuse=False)
    assert {r.verdict for r in got.values()} == {V.PASS}
    assert [row[4] for row in rows] == ["PASS", "PASS"]
    assert not any(row[7] for row in rows), "no reused_from"
    assert "NOT-RUN" not in {row[4] for row in rows}


class Args:
    def __init__(self, no_reuse: bool) -> None:
        self.no_reuse = no_reuse


def _result(verdict: Any) -> Any:
    now = runner.utcnow()
    return runner.LegResult("a", verdict, now, now, None, "", "", "k", "/earlier/run")


def test_a_reused_row_in_a_no_reuse_run_is_an_alarm_that_fails_the_run() -> None:
    alarms = cli._reuse_alarms(Args(True), [_result(V.REUSED), _result(V.PASS)])
    assert len(alarms) == 1 and "a: REUSED from /earlier/run in a --no-reuse run" in alarms[0]
    assert cli._reuse_alarms(Args(False), [_result(V.REUSED)]) == [], "reuse allowed: no alarm"
    assert cli._reuse_alarms(Args(True), [_result(V.PASS)]) == []


def test_a_not_run_leg_never_reads_as_a_pass() -> None:
    """The exit code the final pair is read by: a NOT-RUN row is exit 5, never 0."""
    assert runner.exit_code([_result(V.PASS), _result(V.NOT_RUN)]) == 5
    assert runner.exit_code([_result(V.PASS), _result(V.PASS)]) == 0


def test_the_plan_and_the_run_rank_by_the_measured_medians(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 4: ``_run`` applies durations.json like ``plan`` did; stale guesses no longer order a run."""
    legs = """
[[leg]]
id = "guess-long"
command = "sleep 0.3"
modes = ["check"]
expected_s = 900
timeout_s = 3000

[[leg]]
id = "guess-short"
command = "sleep 0.31"
modes = ["check"]
expected_s = 20
timeout_s = 3000
"""
    table_path = write_table(
        tmp_path / "legs.toml", legs, '[tracks]\nA = { cores = "0", pin = false }\n'
    )
    history = tmp_path / "durations.json"
    history.write_text(json.dumps({"guess-short": [500, 500, 500], "guess-long": [3, 3, 3]}))
    monkeypatch.setattr(durations, "default_path", lambda repo: history)
    monkeypatch.setenv("OT_PIPELINE_GPU_SLOTS", "1:1")
    out = tmp_path / "out"
    code = cli.main(
        ["check", "--only", "guess-long,guess-short", "--legs", str(table_path), "--out", str(out)]
    )
    assert code == 0
    finished = [ln.split("\t")[0] for ln in (out / "status.tsv").read_text().splitlines()]
    assert finished == ["guess-short", "guess-long"], "one core: the measured 500 s leg went first"
