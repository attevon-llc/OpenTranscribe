"""scripts/pipeline/runner.py: exit codes read by contract, bounded legs, the timeline files.

The verdict mapping is the one ``scripts/test/test-matrix.sh`` applies (its ``run_leg_inner``),
so the same exit code reads the same way whichever entry point ran the leg.
"""

from __future__ import annotations

import ast
import asyncio
import os
import re
from pathlib import Path
from typing import Any

import pytest

from tests.unit.tooling._pipeline_pkg import PIPELINE
from tests.unit.tooling._pipeline_pkg import load

model = load("model")
runner = load("runner")
V = model.Verdict


@pytest.mark.parametrize(
    ("contract", "rc", "verdict", "note"),
    [
        ("standard", 0, V.PASS, ""),
        ("standard", 1, V.FAIL, "exit 1"),
        ("standard", 3, V.BLOCKED, "precondition unmet"),
        ("standard", 4, V.ABORT, "operator abort"),
        ("standard", 5, V.SKIP, "NOT MEASURED"),
        ("standard", 70, V.FAIL, "HARNESS FAILED"),
        ("smoke", 0, V.PASS, ""),
        ("smoke", 4, V.SKIP, "NOT MEASURED"),
        ("smoke", 1, V.FAIL, "exit 1"),
        ("smoke", 3, V.FAIL, "exit 3"),
        ("smoke", 70, V.FAIL, "HARNESS FAILED"),
    ],
)
def test_exit_codes_are_read_by_the_legs_contract(
    contract: str, rc: int, verdict: Any, note: str
) -> None:
    got, why = runner.interpret(contract, rc)
    assert got == verdict
    assert note in why


def _leg(command: str, timeout_s: int = 30, contract: str = "standard") -> Any:
    return model.Leg("x", "", command, ("check",), timeout_s, 1, contract=contract)


def _run(leg: Any, tmp_path: Path, **kwargs: Any) -> Any:
    return asyncio.run(
        runner.run_leg(leg, leg.command, tmp_path / "x.log", env=dict(os.environ), **kwargs)
    )


def test_a_harness_failure_is_a_red_labelled_harness_failed(tmp_path: Path) -> None:
    result = _run(_leg("echo broke; exit 70"), tmp_path)
    assert result.verdict == V.FAIL
    assert result.note.startswith("HARNESS FAILED")
    assert (tmp_path / "x.log").read_text() == "broke\n"


def test_a_smoke_not_measured_is_a_skip_never_a_pass(tmp_path: Path) -> None:
    result = _run(_leg("exit 4", contract="smoke"), tmp_path)
    assert result.verdict == V.SKIP


def test_a_leg_past_its_timeout_gets_sigterm_and_fails(tmp_path: Path) -> None:
    marker = tmp_path / "terminated"
    command = f"trap 'touch {marker}; exit 143' TERM; sleep 30 & wait"
    result = _run(_leg(command, timeout_s=1), tmp_path, grace_s=10)
    assert result.verdict == V.FAIL
    assert result.note.startswith("TIMED OUT after 1 s; stopped with SIGTERM")
    assert marker.exists(), "the leg's own TERM trap never ran"
    assert result.wall_s < 10


def test_a_leg_that_ignores_sigterm_is_reported_not_killed(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"
    command = f"trap '' TERM; echo $$ > {pid_file}; for i in 1 2 3 4 5 6; do sleep 0.5; done"
    result = _run(_leg(command, timeout_s=1), tmp_path, grace_s=0.5)
    assert "still running" in result.note
    assert "never SIGKILL" in result.note
    pid = int(pid_file.read_text())
    os.kill(pid, 0)  # still alive: nothing escalated past SIGTERM


def test_a_pinned_leg_runs_under_taskset() -> None:
    assert runner.argv_for("true", (0, 2)) == ["taskset", "-c", "0,2", "bash", "-c", "true"]
    assert runner.argv_for("true", None) == ["bash", "-c", "true"]


def test_timeline_and_status_rows_have_their_columns() -> None:
    start = runner.utcnow()
    row = runner.LegResult("t", V.REUSED, start, start, None, "", "cpu:A/2", "k1", "run-7")
    assert runner.TIMELINE_COLUMNS == (
        "leg",
        "start_utc",
        "end_utc",
        "wall_s",
        "verdict",
        "resources",
        "key",
        "reused_from",
        "note",
    )
    cells = runner.timeline_row(row).split("\t")
    assert len(cells) == len(runner.TIMELINE_COLUMNS)
    assert cells[4] == "REUSED"
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", cells[1])
    assert runner.status_row(row, "abc") == "t\tPASS\tabc\t0\treused_from=run-7"
    failed = runner.LegResult("f", V.FAIL, start, start)
    assert runner.status_row(failed, "abc") == "f\tFAIL\tabc\t0"


def test_the_run_exit_code_follows_the_worst_verdict() -> None:
    now = runner.utcnow()

    def results(*verdicts: Any) -> list[Any]:
        return [runner.LegResult(str(i), v, now, now) for i, v in enumerate(verdicts)]

    assert runner.exit_code(results(V.PASS, V.REUSED)) == 0
    assert runner.exit_code(results(V.PASS, V.NOT_RUN)) == 5
    assert runner.exit_code(results(V.SKIP, V.BLOCKED)) == 3
    assert runner.exit_code(results(V.BLOCKED, V.ABORT)) == 4
    assert runner.exit_code(results(V.ABORT, V.FAIL)) == 1


def test_no_pipeline_code_can_send_sigkill() -> None:
    """A CUDA process killed with SIGKILL can wedge its GPU until the host reboots."""
    sources = [*PIPELINE.glob("*.py"), PIPELINE / "ot-pipeline"]
    assert len(sources) >= 5, sources
    problems: list[str] = []
    for path in sources:
        text = path.read_text(encoding="utf-8")
        if re.search(r"kill\s+-(9|KILL)\b", text):
            problems.append(f"{path.name}: a shell kill -9")
        for node in ast.walk(ast.parse(text)):
            if getattr(node, "attr", getattr(node, "id", None)) == "SIGKILL":
                problems.append(f"{path.name}:{getattr(node, 'lineno', 0)}: names SIGKILL")
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            name = node.func.attr
            via_os = isinstance(node.func.value, ast.Name) and node.func.value.id == "os"
            sig = node.args[-1] if node.args else None
            if (name in {"kill", "killpg"} and via_os) or name == "send_signal":
                if not (isinstance(sig, ast.Attribute) and sig.attr == "SIGTERM"):
                    problems.append(
                        f"{path.name}:{getattr(node, 'lineno', 0)}: a signal other than SIGTERM"
                    )
            elif name == "kill":
                problems.append(f"{path.name}:{getattr(node, 'lineno', 0)}: .kill() sends SIGKILL")
    assert problems == []


def test_every_leg_env_points_its_artefacts_under_the_run_dir(tmp_path: Path) -> None:
    out = tmp_path / "run"
    for leg_id, cards, shards in (("1.2", (), 0), ("rehearse", ("1",), 0), ("test", ("2", "2"), 2)):
        env = runner.leg_env({"KEEP": "1"}, leg_id, out, "otp-1", cards, {}, shards)
        assert env["OT_ARTIFACTS_DIR"] == str(out / "artifacts" / leg_id)
        assert env["OT_PIPELINE_RUN_ID"] == "otp-1"
        assert env["CUDA_DEVICE_ORDER"] == "PCI_BUS_ID"
        assert env["KEEP"] == "1"
    assert env["OT_TEST_SHARDS"] == "2"
    assert env["OT_TEST_SHARD_CARDS"] == "2 2"
    assert env["OT_PIPELINE_GPU_CARDS"] == "2"
    assert "GPU_DEVICE_ID" not in env, "a two-slot leg has no single card to name"


def test_an_exit_three_with_no_output_still_leaves_its_reason_in_the_log(tmp_path: Path) -> None:
    result = _run(_leg("exit 3"), tmp_path)
    assert result.verdict == V.BLOCKED
    log = (tmp_path / "x.log").read_text()
    assert log.strip(), "a BLOCKED leg left an empty log (defect D-023)"
    assert "exit 3" in log
    assert result.note in log


def test_a_leg_that_printed_something_keeps_its_own_log_untouched(tmp_path: Path) -> None:
    _run(_leg("echo refused; exit 3"), tmp_path)
    assert (tmp_path / "x.log").read_text() == "refused\n"


def test_the_timeline_row_carries_the_reason_of_a_leg_that_did_not_pass() -> None:
    start = runner.utcnow()
    blocked = runner.LegResult("b", V.BLOCKED, start, start, 3, "precondition unmet (exit 3)")
    cells = runner.timeline_row(blocked).split("\t")
    assert runner.TIMELINE_COLUMNS[-1] == "note"
    assert len(cells) == len(runner.TIMELINE_COLUMNS)
    assert cells[-1] == "precondition unmet (exit 3)"
    odd = runner.LegResult("o", V.FAIL, start, start, 1, "a\tb\nc")
    assert "\n" not in runner.timeline_row(odd)
    assert len(runner.timeline_row(odd).split("\t")) == len(runner.TIMELINE_COLUMNS)
