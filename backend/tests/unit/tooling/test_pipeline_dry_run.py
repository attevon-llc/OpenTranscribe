"""scripts/pipeline/ot-pipeline end to end: dry run, preconditions, the files a run leaves.

The CLI runs as a subprocess with ``python3 -I`` (no script dir or user site on ``sys.path``) on
planted leg tables, with the host-coordination dir pointed at a scratch folder.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from tests.unit.tooling._pipeline_pkg import CLI
from tests.unit.tooling._pipeline_pkg import ROOT
from tests.unit.tooling._pipeline_pkg import write_table


def _cli(tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    coord = tmp_path / "coord"
    coord.mkdir(exist_ok=True)
    env = dict(os.environ, OT_HOST_COORD_DIR=str(coord), OT_PIPELINE_LOAD_INTERVAL_S="0.2")
    return subprocess.run(
        [sys.executable, "-I", str(CLI), *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _legs(tmp_path: Path, body: str) -> Path:
    return write_table(tmp_path / "legs.toml", body)


TWO = """
[[leg]]
id = "first"
command = "echo {version}"
modes = ["check"]
expected_s = 1
timeout_s = 10

[[leg]]
id = "second"
command = "echo {version}"
modes = ["check"]
expected_s = 1
timeout_s = 10
"""


def test_dry_run_refuses_a_command_line_that_appears_twice(tmp_path: Path) -> None:
    done = _cli(tmp_path, "check", "--dry-run", "--legs", str(_legs(tmp_path, TWO)))
    assert done.returncode == 2, done.stderr
    assert "a command line appears twice: legs first and second both run: echo" in done.stderr


def test_dry_run_prints_the_expanded_commands_and_runs_nothing(tmp_path: Path) -> None:
    legs = _legs(tmp_path, TWO.replace('echo {version}"\nmodes', 'touch ran"\nmodes', 1))
    done = _cli(tmp_path, "check", "--dry-run", "--legs", str(legs))
    assert done.returncode == 0, done.stderr
    version = (ROOT / "VERSION").read_text().strip()
    assert f"echo {version}" in done.stdout
    assert not (ROOT / "ran").exists()


def test_prep_without_a_pinned_head_is_refused_before_any_leg(tmp_path: Path) -> None:
    done = _cli(
        tmp_path,
        "prep",
        "--out",
        str(tmp_path / "out"),
        "--legs",
        str(_legs(tmp_path, TWO.replace('"check"', '"prep"').replace("echo {version}", "true", 1))),
    )
    assert done.returncode == 3, done.stderr
    assert "needs --expect-head" in done.stderr
    assert not (tmp_path / "out").exists()


def test_a_check_run_writes_timeline_status_load_and_verdict(tmp_path: Path) -> None:
    body = """
    [[leg]]
    id = "ok"
    command = "sleep 0.5"
    modes = ["check"]
    expected_s = 1
    timeout_s = 10

    [[leg]]
    id = "unmeasured"
    command = "exit 4"
    contract = "smoke"
    modes = ["check"]
    expected_s = 1
    timeout_s = 10

    [[leg]]
    id = "broken"
    command = "exit 70"
    modes = ["check"]
    expected_s = 1
    timeout_s = 10
    """
    out = tmp_path / "out"
    done = _cli(tmp_path, "check", "--out", str(out), "--legs", str(_legs(tmp_path, body)))
    assert done.returncode == 1, done.stderr
    timeline = [r.split("\t") for r in (out / "timeline.tsv").read_text().splitlines()]
    assert timeline[0] == [
        "leg",
        "start_utc",
        "end_utc",
        "wall_s",
        "verdict",
        "resources",
        "key",
        "reused_from",
        "note",
    ]
    assert {r[0]: r[4] for r in timeline[1:]} == {
        "ok": "PASS",
        "unmeasured": "SKIP",
        "broken": "FAIL",
    }
    status = {
        r.split("\t")[0]: r.split("\t") for r in (out / "status.tsv").read_text().splitlines()
    }
    assert all(len(cells) == 4 for cells in status.values())
    assert status["ok"][1] == "PASS"
    verdict = (out / "verdict.txt").read_text()
    assert verdict.startswith("FAIL (check)")
    assert "broken: FAIL HARNESS FAILED" in verdict
    assert "ADVISORY" in verdict
    assert (out / "load.tsv").read_text().startswith("utc\tload1\tram_used_mib")
    assert (out / "ok.log").exists()


def test_plan_prints_a_predicted_timeline(tmp_path: Path) -> None:
    done = _cli(
        tmp_path,
        "plan",
        "check",
        "--legs",
        str(_legs(tmp_path, TWO.replace("echo {version}", "true", 1))),
    )
    assert done.returncode == 0, done.stderr
    assert "predicted wall: 1 s" in done.stdout


def test_the_shipped_prep_and_round_plans_name_no_command_twice(tmp_path: Path) -> None:
    for mode in (["prep"], ["round", "9.9.9"]):
        done = _cli(tmp_path, *mode, "--dry-run")
        assert done.returncode == 0, done.stderr
        assert "scripts/release/release.sh test" in done.stdout


def test_the_shipped_prep_plan_has_no_pending_leg(tmp_path: Path) -> None:
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()
    result = _cli(tmp_path, "prep", "--dry-run", "--expect-head", head)
    assert "PENDING" not in result.stdout, result.stdout
