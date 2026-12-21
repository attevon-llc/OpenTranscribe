"""The browser and backend runners take a shard's slice by environment, and change nothing without it.

Sharded release ``test`` (``scripts/release/60-test.sh`` with ``OT_TEST_SHARDS>1``) runs each shard
on its own stack through ``run-dev-tests.sh``, which calls ``run-e2e.sh`` and
``run-integration-tests.sh`` with fixed arguments, so the slice travels by environment:
``E2E_PHASES`` / ``E2E_SPLIT`` (e2e phase 1 split with pytest-split, plus the shard manifest and the
unsplit reference) and ``GATE_LIVE_SPLIT`` / ``GATE_PHASES`` (the live integration lane). The REAL
script text is run, from the phase helpers to the end, with a stub interpreter that logs each
pytest call.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
E2E = REPO / "scripts" / "test" / "e2e" / "run-e2e.sh"
PHASE1 = "not visual and not chat and not support_access and not first_run"


def _extract(script: Path, name: str) -> str:
    source = script.read_text(encoding="utf-8")
    start = source.index(f"{name}() {{")
    return source[start : source.index("\n}\n", start) + 3]


def _stub_python(tmp_path: Path) -> Path:
    """Logs ``OT_SHARD_MANIFEST`` and argv per pytest call and writes a clean junit report."""
    stub = tmp_path / "python"
    stub.write_text(
        textwrap.dedent(f"""\
        #!/bin/bash
        [[ "$1" == "-" ]] && exec {sys.executable} "$@"
        printf 'manifest=%s argv=%s\\n' "${{OT_SHARD_MANIFEST:-}}" "$*" >>"{tmp_path}/calls"
        for a in "$@"; do
            case "$a" in --junitxml=*) printf '%s' '<testsuites><testsuite skipped="0" tests="1"/></testsuites>' >"${{a#--junitxml=}}" ;; esac
        done
        exit 0
        """)
    )
    stub.chmod(0o755)
    return stub


def _run_e2e(
    tmp_path: Path, env: dict[str, str], python: Path | None = None
) -> tuple[int, list[str], str]:
    """``python`` replaces the logging stub; it must log to ``tmp_path / "calls"`` the same way."""
    source = E2E.read_text(encoding="utf-8")
    tail = source[source.index("e2e_phase_on() {") :]
    helpers = "".join(
        _extract(E2E, f)
        for f in ("phase_skipped", "resolve_phase", "e2e_failure_code", "enforce_skip_ceiling")
    )
    harness = f"""
        set -euo pipefail
        RED='' GREEN='' YELLOW='' NC=''
        VENV_PY={str(python or _stub_python(tmp_path))!r}
        PROJECT_ROOT={str(REPO)!r}
        E2E_ARTIFACT_DIR={str(tmp_path / "art")!r}
        E2E_FRONTEND_URL=http://localhost:1 E2E_BACKEND_URL=http://localhost:2
        ARGS=(backend/tests/e2e/) WHOLE_TREE=true WORKERS=3
        SKIP_REASONS=(-rs) EXIT_NOT_MEASURED=4 EXIT_HARNESS=70
        E2E_SKIP_CEILING=23 E2E_CHAT_SKIP_CEILING=2 E2E_VISUAL_SKIP_CEILING=0
        NOT_MEASURED_PHASES=()
        {helpers}
        {tail}
    """
    (tmp_path / "art").mkdir(exist_ok=True)
    # A pipeline run exports OT_* switches (OT_TEST_STORE_DURATIONS ...): the runner must see only what a test sets.
    base = {k: v for k, v in os.environ.items() if not k.startswith(("E2E_", "OT_"))}
    proc = subprocess.run(
        ["bash", "-c", harness],
        capture_output=True,
        text=True,
        env={**base, **env},
        timeout=60,
        check=False,
    )
    calls_file = tmp_path / "calls"
    calls = calls_file.read_text().splitlines() if calls_file.exists() else []
    return proc.returncode, calls, proc.stderr


def test_without_shard_variables_the_three_phases_run_unchanged(tmp_path: Path) -> None:
    rc, calls, err = _run_e2e(tmp_path, {})
    assert rc == 0, err
    assert len(calls) == 3, calls
    assert all(c.startswith("manifest= ") for c in calls), calls
    assert not any("--splits" in c or "shard_manifest" in c or "--collect-only" in c for c in calls)
    assert f"-m {PHASE1} -n 3 --dist loadfile -rs --junitxml=" in calls[0]
    assert calls[0].endswith("e2e-phase1.xml"), "nothing may follow the phase-1 junit flag"
    assert "-m chat -n 2" in calls[1] and "-m visual and not visual_corpus" in calls[2]


def test_a_split_shard_runs_its_group_and_writes_both_manifests(tmp_path: Path) -> None:
    rc, calls, err = _run_e2e(tmp_path, {"E2E_PHASES": "phase1", "E2E_SPLIT": "2/2"})
    assert rc == 0, err
    assert len(calls) == 2, calls
    reference, shard = calls
    art = tmp_path / "art"
    assert reference.startswith(f"manifest={art}/e2e-phase1.full.manifest ")
    assert "--collect-only" in reference and "--splits" not in reference
    assert f"-m {PHASE1}" in reference and "-p tests.shard_manifest" in reference
    assert shard.startswith(f"manifest={art}/e2e-phase1.manifest ")
    assert "--splits 2 --group 2 --splitting-algorithm duration_based_chunks" in shard
    assert f"-m {PHASE1} backend/tests/e2e/" in reference, "the reference is phase 1's selection"
    assert "-p tests.shard_manifest" in shard and "--collect-only" not in shard


def test_a_shard_runs_only_the_phases_it_owns(tmp_path: Path) -> None:
    rc, calls, err = _run_e2e(tmp_path, {"E2E_PHASES": "chat visual"})
    assert rc == 0, err
    assert len(calls) == 2 and not any(PHASE1 in c for c in calls), calls


@pytest.mark.parametrize(
    "env",
    [
        {"E2E_PHASES": "phase1 chats"},
        {"E2E_PHASES": "   "},
        {"E2E_SPLIT": "3/2"},
        {"E2E_SPLIT": "1-2"},
        {"E2E_SPLIT": "0/2"},
    ],
)
def test_a_malformed_shard_variable_is_a_usage_error_not_an_empty_run(
    tmp_path: Path, env: dict[str, str]
) -> None:
    rc, calls, _ = _run_e2e(tmp_path, env)
    assert rc == 2 and calls == []


# ── run-integration-tests.sh: the live lane split and the live-only shard ─────────────────────

GATE = REPO / "scripts" / "test" / "run-integration-tests.sh"
_SUMMARY = 'echo -e "${BLUE}========================================${NC}"\nif (('


def _run_gate(tmp_path: Path, env: dict[str, str]) -> tuple[int, list[str], str]:
    """Run the gate from its shard parsing through phase 10 with every phase runner stubbed."""
    source = GATE.read_text(encoding="utf-8")
    start = source.index("# A release `test` shard's slice")
    end = source.index("CLEANUP=false\n", start) + len("CLEANUP=false\n")
    parse = source[start:end]
    phases = source[source.index("# 1. The main suite") : source.index(_SUMMARY)]
    log = tmp_path / "calls"
    harness = f"""
        set -euo pipefail
        RED='' GREEN='' YELLOW='' BLUE='' NC=''
        PROJECT_ROOT={str(REPO)!r} SCRIPT_DIR={str(GATE.parent)!r}
        GATE_ARTIFACT_DIR={str(tmp_path)!r} RUN_SCRATCH={str(tmp_path / "scratch")!r}
        mkdir -p "$RUN_SCRATCH"
        PYTEST_PY=pytest-stub VENV_PY=venv-stub PYTEST_RUNTIME=container T4_PID=""
        pytest-stub() {{ printf 'collect manifest=%s argv=%s\\n' "${{OT_SHARD_MANIFEST:-}}" "$*" >>{str(log)!r}; }}
        venv-stub() {{ :; }}
        run_phase_watching_skips() {{
            printf 'phase %s manifest=%s argv=%s\\n' "$1" "${{OT_SHARD_MANIFEST:-}}" "${{*:3}}" >>{str(log)!r}
        }}
        run_phase() {{ printf 'phase %s\\n' "$1" >>{str(log)!r}; }}
        t4_stack_independent_phases() {{ printf 'phase T4 tail\\n' >>{str(log)!r}; }}
        lane_save() {{ : >"$1/failed"; }}
        lane_load() {{ :; }}
        gate_synonyms_env() {{ :; }}
        UNIT_ENV=() UNIT_SELECTION=() COV_ARGS=() SKIP_REASONS=(-rs) DURATIONS=() NO_SELECT=()
        FIPS_MODE_SUITES=(tests/security) STACK_INCOMPLETE=() REDIS_ENV=() ENGINE_ENV=() GPU_ENV=()
        INTEGRATION_SELECTION=integration GPU_SELECTION=gpu
        FAILED_PHASES=() SKIPPED_PHASES=() HARNESS_PHASES=()
        RUN_GPU=true SEARCH_QUALITY=true E2E_SMOKE=true CLEANUP=true COVERAGE=false
        UNIT_SKIP_CEILING=0 FIPS_SKIP_CEILING=0 INTEGRATION_SKIP_CEILING=0 GPU_SKIP_CEILING=0
        SCHEMA_DRIFT_SKIP_CEILING=0 SEARCH_QUALITY_SKIP_CEILING=0
        {parse}
        {phases}
    """
    base = {k: v for k, v in os.environ.items() if not k.startswith(("GATE_", "OT_SHARD"))}
    proc = subprocess.run(
        ["bash", "-c", harness],
        capture_output=True,
        text=True,
        env={**base, **env},
        timeout=60,
        check=False,
    )
    calls = log.read_text().splitlines() if log.exists() else []
    return proc.returncode, calls, proc.stderr


def _titles(calls: list[str]) -> list[str]:
    return [c.split(" manifest=")[0] for c in calls]


def test_without_shard_variables_every_gate_phase_runs_unsplit(tmp_path: Path) -> None:
    rc, calls, err = _run_gate(tmp_path, {})
    assert rc == 0, err
    titles = _titles(calls)
    for phase in (
        "phase Unit/API suite",
        "phase Security suites (FIPS_MODE=true)",
        "phase Integration-marked tests (self-contained)",
        "phase T4 tail",
        "phase Integration-marked tests",
        "phase GPU-marked tests",
        "phase Model-vs-schema drift",
    ):
        assert phase in titles, (phase, titles)
    assert not any("collect" in t for t in titles)
    assert not any("--splits" in c or "shard_manifest" in c for c in calls), calls


def test_the_live_only_shard_runs_its_live_group_and_nothing_else(tmp_path: Path) -> None:
    rc, calls, err = _run_gate(
        tmp_path, {"GATE_PHASES": "live-integration", "GATE_LIVE_SPLIT": "2/2"}
    )
    assert rc == 0, err
    assert _titles(calls) == ["collect", "phase Integration-marked tests"], calls
    reference, live = calls
    assert f"manifest={tmp_path}/integration.full.manifest " in reference
    assert "--collect-only" in reference and "--splits" not in reference
    assert f"manifest={tmp_path}/integration.manifest " in live
    assert "--splits 2 --group 2 --splitting-algorithm duration_based_chunks" in live
    # The reference collects exactly the live lane's selection.
    for part in (
        "tests/integration/ tests/api/test_selective_reprocess.py tests/eval/",
        "--ignore=",
        "-m integration",
    ):
        assert part in reference and part in live, part


def test_the_first_shard_runs_every_phase_and_its_live_group(tmp_path: Path) -> None:
    rc, calls, err = _run_gate(tmp_path, {"GATE_LIVE_SPLIT": "1/2"})
    assert rc == 0, err
    titles = _titles(calls)
    assert (
        "phase Unit/API suite" in titles
        and "phase Integration-marked tests (self-contained)" in titles
    )
    live = next(c for c in calls if c.startswith("phase Integration-marked tests manifest="))
    assert "--group 1" in live
    sc = next(c for c in calls if c.startswith("phase Integration-marked tests (self-contained)"))
    assert "--splits" not in sc and "manifest= " in sc, "only the live lane is split"


@pytest.mark.parametrize(
    "env", [{"GATE_PHASES": "integration"}, {"GATE_LIVE_SPLIT": "3/2"}, {"GATE_LIVE_SPLIT": "x"}]
)
def test_a_malformed_gate_shard_variable_is_a_usage_error(
    tmp_path: Path, env: dict[str, str]
) -> None:
    rc, calls, _ = _run_gate(tmp_path, env)
    assert rc == 2 and calls == []
