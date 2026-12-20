"""The engine role smoke runs once per release ``test`` stage, not once per run-dev-tests.sh call.

``run-dev-tests.sh`` runs the smoke once and marks it done for the gate it calls; ``60-test.sh``
calls ``run-dev-tests.sh`` once, so the stage runs it once. The real function is sourced from
``scripts/lib/engine-smoke-phase.sh`` with ``run_phase`` stubbed.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
LIB = REPO / "scripts" / "lib" / "engine-smoke-phase.sh"
STAGE = REPO / "scripts" / "release" / "60-test.sh"


def _phase(*, backend: str = "true", **env: str) -> subprocess.CompletedProcess[str]:
    script = f"""
set -uo pipefail
source "{LIB}"
REPO_ROOT=/nonexistent RUN_BACKEND={backend} RUN_E2E=false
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


def test_a_frontend_only_call_runs_no_smoke() -> None:
    """The gate's frontend phase (no backend, no e2e) has no engine to smoke."""
    proc = _phase(backend="false")
    assert "RAN" not in proc.stdout
    assert "rc=0 at_entry=" in proc.stdout


def test_the_release_stage_calls_the_gate_once_and_leaves_the_smoke_to_it() -> None:
    """One run-dev-tests.sh call per stage that can smoke the engine, so it runs the smoke
    itself; marking it done beforehand would skip the only smoke of the stage. The one other
    call is the deferred frontend phase, which is ``--frontend-only`` and nothing more."""
    lines = STAGE.read_text(encoding="utf-8").splitlines()
    calls = [
        ln.strip()
        for ln in lines
        if ln.lstrip().startswith("./scripts/test/run-dev-tests.sh --")
        and "print-overlay" not in ln
    ]
    frontend = [
        ln for ln in calls if ln.startswith("./scripts/test/run-dev-tests.sh --frontend-only ")
    ]
    gate = [ln for ln in calls if ln not in frontend]
    assert len(gate) == 1, f"a second gate call would smoke the engine again: {gate}"
    assert len(frontend) <= 1, frontend
    assert all(
        flag not in ln
        for ln in frontend
        for flag in ("--backend-only", "--e2e", "--full", "--fast")
    ), f"the frontend call must stay frontend-only: {frontend}"
    assert not [
        ln for ln in lines if "OT_ENGINE_SMOKE_AT_ENTRY" in ln and not ln.lstrip().startswith("#")
    ]
