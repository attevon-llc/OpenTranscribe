"""The gate scripts say "the harness failed" (exit 70), apart from "a test failed" (exit 1).

``run-backend-tests.sh`` already reserves 70 (sysexits EX_SOFTWARE) for a run that ended without a
test recorded as failed; the three scripts that wrap it did not, so a harness failure reached the
operator as either a product failure or, through pytest's own 2 to 4, as NOT MEASURED. The rule pinned
here, per script: a failed test (1) outranks a harness failure (70), which outranks NOT MEASURED.
The REAL shell functions are lifted out of the real scripts, as in test_e2e_runner_skip_accounting.py.
"""

from __future__ import annotations

import re
import subprocess
import textwrap
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
_GATE = _REPO / "scripts" / "test" / "run-integration-tests.sh"
_GATE_LIB = _REPO / "scripts" / "lib" / "gate-tail-phases.sh"
_DEV = _REPO / "scripts" / "test" / "run-dev-tests.sh"
_E2E = _REPO / "scripts" / "test" / "e2e" / "run-e2e.sh"
_DOCS = _REPO / "scripts" / "build" / "docs-build.sh"


def _extract(script: Path, name: str) -> str:
    source = script.read_text(encoding="utf-8")
    start = source.index(f"{name}() {{")
    return source[start : source.index("\n}\n", start) + 3]


def _const(script: Path, name: str) -> int:
    match = re.search(rf"^{name}=(\d+)\b", script.read_text(encoding="utf-8"), re.M)
    assert match, f"{name} is not declared in {script.name}"
    return int(match.group(1))


def _bash(body: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", textwrap.dedent(body)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_the_integration_gate_exits_70_for_a_harness_only_failure() -> None:
    proc = _bash(f"""
        set -uo pipefail
        BLUE='' RED='' GREEN='' YELLOW='' NC=''
        FAILED_PHASES=(); SKIPPED_PHASES=(); HARNESS_PHASES=()
        {_extract(_GATE, "run_phase")}
        phase_clock_start() {{ :; }}; phase_clock_end() {{ :; }}
        {_extract(_GATE_LIB, "gate_exit_code")}
        harness() {{ return 70; }}
        run_phase "harness phase" harness >/dev/null
        echo "harness-only=$(gate_exit_code)"
        broken() {{ return 1; }}
        run_phase "failing phase" broken >/dev/null
        echo "with-failure=$(gate_exit_code)"
    """)
    assert proc.returncode == 0, proc.stderr
    assert "harness-only=70" in proc.stdout
    assert "with-failure=1" in proc.stdout


def test_the_integration_gate_keeps_not_measured_below_a_harness_failure() -> None:
    proc = _bash(f"""
        set -uo pipefail
        BLUE='' RED='' GREEN='' YELLOW='' NC=''
        FAILED_PHASES=(); SKIPPED_PHASES=(); HARNESS_PHASES=()
        {_extract(_GATE, "run_phase")}
        phase_clock_start() {{ :; }}; phase_clock_end() {{ :; }}
        {_extract(_GATE_LIB, "gate_exit_code")}
        unmeasured() {{ return 4; }}; harness() {{ return 70; }}
        run_phase "a" unmeasured >/dev/null
        echo "not-measured=$(gate_exit_code)"
        run_phase "b" harness >/dev/null
        echo "both=$(gate_exit_code)"
    """)
    assert proc.returncode == 0, proc.stderr
    assert "not-measured=4" in proc.stdout
    assert "both=70" in proc.stdout


@pytest.mark.parametrize(
    ("statuses", "expected"),
    [
        ('("PASS")', 0),
        ('("PASS" "NOT MEASURED (phase exit 4)")', 5),
        ('("HARNESS FAILED (phase exit 70)")', 70),
        ('("NOT MEASURED (phase exit 4)" "HARNESS FAILED (phase exit 70)")', 70),
        ('("HARNESS FAILED (phase exit 70)" "FAIL (exit 1)")', 1),
        ('("FAIL (exit 1)" "HARNESS FAILED (phase exit 70)")', 1),
    ],
)
def test_the_dev_gate_orders_failed_over_harness_over_not_measured(
    statuses: str, expected: int
) -> None:
    proc = _bash(f"""
        set -uo pipefail
        EXIT_GATE=1; EXIT_NOT_MEASURED=5; EXIT_HARNESS={_const(_DEV, "EXIT_HARNESS")}
        PHASE_STATUS={statuses}
        {_extract(_DEV, "overall_exit_code")}
        overall_exit_code
    """)
    assert proc.stdout.strip() == str(expected), proc.stderr


def test_the_dev_gate_renders_a_phase_exit_70_as_a_harness_failure(tmp_path: Path) -> None:
    proc = _bash(f"""
        set -uo pipefail
        GREEN='' RED='' YELLOW='' NC=''
        REPORT_DIR={tmp_path}
        PHASE_NOT_MEASURED_EXIT=4; EXIT_HARNESS={_const(_DEV, "EXIT_HARNESS")}
        PHASE_NAMES=(); PHASE_STATUS=(); PHASE_LOGS=(); PHASE_SECONDS=()
        {_extract(_DEV, "run_phase")}
        stand_in() {{ return 70; }}
        run_phase "backend" stand_in >/dev/null
        echo "${{PHASE_STATUS[0]}}"
    """)
    assert proc.stdout.strip().startswith("HARNESS FAILED"), proc.stdout + proc.stderr


@pytest.mark.parametrize(
    ("statuses", "expected"),
    [
        ("0 0 0", 0),
        ("1 0 0", 1),
        ("0 3 0", 70),
        ("0 0 4", 70),
        ("2 0 0", 70),
        ("1 3 0", 1),
    ],
)
def test_the_e2e_runner_separates_pytest_failures_from_harness_failures(
    statuses: str, expected: int
) -> None:
    proc = _bash(f"""
        set -uo pipefail
        EXIT_HARNESS={_const(_E2E, "EXIT_HARNESS")}
        {_extract(_E2E, "e2e_failure_code")}
        e2e_failure_code {statuses}
    """)
    assert proc.stdout.strip() == str(expected), proc.stderr


def test_docs_build_reports_not_measured_for_a_whole_tree_run_with_no_node_modules() -> None:
    source = _DOCS.read_text(encoding="utf-8")
    skip = source.index("OT_PRECOMMIT_ALL_FILES")
    assert "exit 4" in source[skip : skip + 400]
