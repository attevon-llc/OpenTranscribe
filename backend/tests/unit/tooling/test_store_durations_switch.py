"""``OT_TEST_STORE_DURATIONS=1`` (``ot-pipeline prep --store-durations``) reaches both shard runners.

Both build their pytest-split arguments from a shard variable (``E2E_SPLIT`` / ``GATE_LIVE_SPLIT``)
and passed ``--durations-path`` only, so the files that later splits are balanced on were never
written. With the switch each adds ``--store-durations``; without it neither does.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.unit.tooling._pipeline_pkg import load
from tests.unit.tooling._pipeline_pkg import write_table
from tests.unit.tooling.test_release_test_shard_runners import REPO
from tests.unit.tooling.test_release_test_shard_runners import _run_e2e

pytestmark = pytest.mark.unit

GATE_SHARD = REPO / "scripts" / "lib" / "gate-shard.sh"


def _gate_args(tmp_path: Path, switch: str | None, durations_path: str | None = None) -> list[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GATE_", "OT_TEST_STORE"))}
    env.update(GATE_LIVE_SPLIT="1/2", GATE_ARTIFACT_DIR=str(tmp_path / "art"))
    if durations_path is not None:
        env["GATE_DURATIONS_PATH"] = durations_path
    if switch is not None:
        env["OT_TEST_STORE_DURATIONS"] = switch
    done = subprocess.run(
        ["bash", "-c", f"set -euo pipefail; source {GATE_SHARD}; gate_shard_split"],
        capture_output=True,
        text=True,
        env=env,
        cwd=tmp_path,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.splitlines()


def test_the_live_lane_split_adds_store_durations_only_when_asked(tmp_path: Path) -> None:
    assert "--store-durations" in _gate_args(tmp_path, "1")
    assert "--durations-path" in _gate_args(tmp_path, "1")
    assert "--store-durations" not in _gate_args(tmp_path, None)
    assert "--store-durations" not in _gate_args(tmp_path, "0")


def test_storing_durations_makes_the_parent_of_the_path_and_not_otherwise(tmp_path: Path) -> None:
    """pytest-split opens the path for writing at session finish and creates no directory
    (D-026: FileNotFoundError after every test passed). A run that does not store only reads it."""
    target = tmp_path / "fresh" / "durations" / "integration-live.json"
    _gate_args(tmp_path, None, str(target))
    assert not target.parent.exists(), "a run without --store-durations must create nothing"
    _gate_args(tmp_path, "1", str(target))
    assert target.parent.is_dir()


def test_a_relative_durations_path_is_anchored_at_the_repo_root(tmp_path: Path) -> None:
    """The gate runs pytest from backend/, the shard runner names the file from the repo root."""
    args = _gate_args(tmp_path, None, ".test-matrix/durations/x.json")
    given = args[args.index("--durations-path") + 1]
    assert given == str(REPO / ".test-matrix" / "durations" / "x.json")


def test_pytest_split_stores_durations_into_a_directory_the_gate_made(tmp_path: Path) -> None:
    """The real plugin, driven by the gate's own argument list, ends the session with the file."""
    suite = tmp_path / "suite"
    suite.mkdir()
    (suite / "test_one.py").write_text("def test_a():\n    pass\n\n\ndef test_b():\n    pass\n")
    target = tmp_path / "out" / "durations" / "integration-live.json"
    args = _gate_args(tmp_path, "1", str(target))
    plugin = args.index("tests.shard_manifest")
    split_args = args[plugin + 1 :]
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-o",
            "addopts=",
            "-p",
            "no:xdist",
            *split_args,
            str(suite),
        ],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert json.loads(target.read_text()), "no durations were stored"


def test_the_e2e_phase_one_split_adds_store_durations_only_when_asked(tmp_path: Path) -> None:
    (tmp_path / "on").mkdir()
    (tmp_path / "off").mkdir()
    _, with_switch, err = _run_e2e(
        tmp_path / "on",
        {"E2E_PHASES": "phase1", "E2E_SPLIT": "1/2", "OT_TEST_STORE_DURATIONS": "1"},
    )
    shard = with_switch[-1]
    assert "--durations-path" in shard and "--store-durations" in shard, (shard, err)
    assert "--store-durations" not in with_switch[0], "the unsplit reference stores nothing"
    _, without, _ = _run_e2e(tmp_path / "off", {"E2E_PHASES": "phase1", "E2E_SPLIT": "1/2"})
    assert "--store-durations" not in without[-1]


def test_the_e2e_runner_makes_the_durations_directory_only_when_storing(tmp_path: Path) -> None:
    """Same D-026 defect as the gate: pytest-split writes the file and creates no directory."""
    target = tmp_path / "fresh" / "durations" / "e2e-phase1.json"
    base = {"E2E_PHASES": "phase1", "E2E_SPLIT": "1/2", "E2E_DURATIONS_PATH": str(target)}
    (tmp_path / "off").mkdir()
    _run_e2e(tmp_path / "off", base)
    assert not target.parent.exists(), "a run without --store-durations must create nothing"
    (tmp_path / "on").mkdir()
    _run_e2e(tmp_path / "on", {**base, "OT_TEST_STORE_DURATIONS": "1"})
    assert target.parent.is_dir()


# ── the writer and the reader of .test-matrix/pipeline/durations.json ─────────────────────────

durations = load("durations")
runner = load("runner")
model = load("model")


def _result(leg: str, verdict: str, wall_s: int) -> object:
    start = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
    return runner.LegResult(
        leg, model.Verdict(verdict), start, start + dt.timedelta(seconds=wall_s)
    )


def test_the_median_of_the_last_three_passes_is_kept(tmp_path: Path) -> None:
    path = tmp_path / "durations.json"
    for wall in (900, 10, 20, 40):
        durations.record(path, "prep", [_result("1.2", "PASS", wall)])
    assert json.loads(path.read_text())["1.2"] == [10, 20, 40]
    assert durations.medians(durations.read(path)) == {"1.2": 20}


def test_only_a_pass_in_prep_or_round_is_recorded(tmp_path: Path) -> None:
    path = tmp_path / "durations.json"
    durations.record(path, "prep", [_result("a", "FAIL", 5), _result("b", "REUSED", 5)])
    durations.record(path, "check", [_result("c", "PASS", 5)])
    assert not path.exists()


def test_plan_reads_the_medians_in_place_of_expected_s(tmp_path: Path) -> None:
    legs = write_table(
        tmp_path / "legs.toml",
        """
        [[leg]]
        id = "one"
        command = "true"
        modes = ["prep"]
        expected_s = 600
        timeout_s = 900
        """,
    )
    path = tmp_path / "durations.json"
    table = model.load(legs)
    assert durations.apply(table, path).legs["one"].expected_s == 600
    durations.record(path, "prep", [_result("one", "PASS", 30)])
    assert durations.apply(table, path).legs["one"].expected_s == 30
