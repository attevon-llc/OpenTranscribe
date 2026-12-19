"""Exit 70 ("harness failed") is a red verdict labelled HARNESS FAILED, in the matrix and in ``test``.

run-backend-tests.sh, run-integration-tests.sh, run-dev-tests.sh and run-e2e.sh exit 70
(sysexits.h EX_SOFTWARE) when their own harness broke and no test verdict exists. The two callers
that turn exit codes into verdicts, ``scripts/test/test-matrix.sh`` and
``scripts/release/60-test.sh``, must record it as a failure that says so: never PASS, never a
not-measured SKIP, and not silently the same line as a product failure.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.unit.tooling._matrix_scratch import REPO
from tests.unit.tooling._matrix_scratch import run_matrix
from tests.unit.tooling._matrix_scratch import scratch_repo

pytestmark = pytest.mark.unit

TEST_STAGE = REPO / "scripts" / "release" / "60-test.sh"
_LEG_CMD = "backend/venv/bin/python3 scripts/guards/audit-route-coverage.py --json"


def _run_leg_exiting(tmp_path: Path, code: int) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Run the real dispatcher in a scratch repo where leg 1.8's command exits ``code``."""
    root = scratch_repo(tmp_path, {_LEG_CMD: f"exit {code}"})
    proc = run_matrix(root, "--only", "1.8")
    [run_dir] = (root / ".test-matrix").iterdir()
    return proc, run_dir


def test_the_matrix_records_exit_70_as_a_red_leg_labelled_harness_failed(tmp_path: Path) -> None:
    proc, run_dir = _run_leg_exiting(tmp_path, 70)
    assert proc.returncode == 1, proc.stderr
    assert (run_dir / "status.tsv").read_text().split("\t")[:2] == ["1.8", "FAIL"]
    assert "HARNESS FAILED" in (run_dir / "REPORT.md").read_text()
    assert "HARNESS FAILED" in proc.stderr


def test_a_product_failure_is_not_labelled_harness_failed(tmp_path: Path) -> None:
    """CONTROL: exit 1 is a plain FAIL, so the label means something."""
    proc, run_dir = _run_leg_exiting(tmp_path, 1)
    assert proc.returncode == 1, proc.stderr
    assert (run_dir / "status.tsv").read_text().split("\t")[:2] == ["1.8", "FAIL"]
    assert "HARNESS FAILED" not in (run_dir / "REPORT.md").read_text() + proc.stderr


def _rc_reason(what: str, rc: int) -> str:
    body = subprocess.run(
        ["sed", "-n", "/^rc_reason()/,/^}/p", str(TEST_STAGE)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert body.strip(), "rc_reason() not found in 60-test.sh"
    out = subprocess.run(
        ["bash", "-c", f'{body}\nrc_reason "$1" "$2"', "_", what, str(rc)],
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.strip()


def test_the_test_stage_labels_exit_70_harness_failed() -> None:
    assert _rc_reason("run-dev-tests.sh", 70).startswith("HARNESS FAILED: run-dev-tests.sh")
    assert _rc_reason("run-dev-tests.sh", 1) == "run-dev-tests.sh exited 1"


def test_every_runner_failure_in_the_test_stage_goes_through_rc_reason() -> None:
    """A fail record that spells its own ``exited $rc`` would lose the label for that runner, and
    only 5 (not measured) may be translated: 70 must reach the fail branch untouched."""
    code = "\n".join(
        ln for ln in TEST_STAGE.read_text().splitlines() if not ln.lstrip().startswith("#")
    )
    for criterion in ("first-run-wizard-e2e", "integration-gate", "auth-e2e"):
        assert f'record {criterion} fail "$(rc_reason ' in code, criterion
    assert 'record release-e2e-journeys fail "$(rc_reason ' in code
    assert "exited $" not in code.replace("exited 70", "").replace("exited $2", ""), (
        "a fail detail spells the exit code itself instead of rc_reason"
    )
    assert "rc == 70" not in code and "rc=4" in code and "((rc == 5))" in code
