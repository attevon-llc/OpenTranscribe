"""The engine role smoke runs once per release ``test`` stage, not once per run-dev-tests.sh call.

``60-test.sh`` calls ``run-dev-tests.sh`` twice against one stack (the gate, then the release
journeys) and each call began with ``engine_smoke_phase``. The real function is sourced from
``scripts/lib/engine-smoke-phase.sh`` with ``run_phase`` stubbed.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
LIB = REPO / "scripts" / "lib" / "engine-smoke-phase.sh"
STAGE = REPO / "scripts" / "release" / "60-test.sh"


def _phase(**env: str) -> subprocess.CompletedProcess[str]:
    script = f"""
set -uo pipefail
source "{LIB}"
REPO_ROOT=/nonexistent RUN_BACKEND=true RUN_E2E=false
PHASE_STATUS=()
run_phase() {{ echo "RAN $1"; PHASE_STATUS+=(PASS); }}
engine_smoke_phase; echo "rc=$? at_entry=${{OT_ENGINE_SMOKE_AT_ENTRY:-}}"
"""
    clean = {k: v for k, v in os.environ.items() if k != "OT_ENGINE_SMOKE_AT_ENTRY"}
    return subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, env={**clean, **env}, timeout=30
    )


def test_a_first_call_runs_the_smoke_and_marks_it_done_for_its_children() -> None:
    out = _phase().stdout
    assert "RAN engine readiness" in out
    assert "rc=0 at_entry=parent" in out


def test_a_call_whose_caller_already_ran_it_skips_it_and_says_so() -> None:
    proc = _phase(OT_ENGINE_SMOKE_AT_ENTRY="parent")
    assert "RAN" not in proc.stdout
    assert "rc=0" in proc.stdout
    assert "already run against this stack" in proc.stderr


def test_the_release_stage_marks_only_its_second_call() -> None:
    lines = STAGE.read_text(encoding="utf-8").splitlines()
    calls = [
        i
        for i, ln in enumerate(lines)
        if ln.lstrip().startswith("./scripts/test/run-dev-tests.sh --")
        and "print-overlay" not in ln
    ]
    assert len(calls) == 2, calls
    mark = [
        i for i, ln in enumerate(lines) if ln.strip() == "export OT_ENGINE_SMOKE_AT_ENTRY=parent"
    ]
    assert len(mark) == 1, "exactly one place marks the smoke done"
    assert calls[0] < mark[0] < calls[1], "after the first call (which runs it), before the second"
