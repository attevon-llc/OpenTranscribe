"""scripts/engine/engine-smoke.sh: each of its claims can fail alone, and nothing resolvable is NOT MEASURED.

Runs the real script against a fake `docker` (compose-label listing plus `exec`/`inspect`/`top`)
and a fake `nvidia-smi`. Not covered: a real engine, real device memory.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from tests.unit.tooling._fake_docker_ps import FAKE_DOCKER_HEAD

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
SCRIPT = REPO / "scripts" / "engine" / "engine-smoke.sh"

FAKE_DOCKER = (
    FAKE_DOCKER_HEAD
    + r"""elif a[0] == "inspect" and "RestartCount" in " ".join(a):
    print(st["restarts"])
elif a[0] == "inspect":
    print("[{}]")
elif a[0] == "top":
    print("PID\n4242")
elif a[0] == "cp":
    sys.exit(0)
elif a[0] == "exec":
    rest = a[2:]
    if rest[:3] == ["python", "-m", "app.scripts.engine_role_probe"]:
        open(os.environ["FAKE_ENGINE_STATE"] + ".args", "w").write(" ".join(a[1:]))
        print("\n".join(st["probe_lines"]))
        sys.exit(st["probe_rc"])
    if rest[:2] == ["ot-engine", "healthcheck"]:
        sys.exit(0 if st["ready"] else 1)
    if rest[:3] == ["ot-engine", "models", "list"]:
        print("\n".join(st["sets"]))
    elif rest[:3] == ["ot-engine", "models", "status"]:
        bad = rest[4] in st["unverified"]
        print("missing" if bad else "verified")
        sys.exit(1 if bad else 0)
    elif rest[0] == "printenv":
        print(st["profile"])
"""
)


def _run(
    tmp_path: Path, *, nvidia: str | None = "", backend: bool = True, **state: object
) -> subprocess.CompletedProcess[str]:
    base = {
        "restarts": 0,
        "ready": True,
        "sets": ["diarize", "embed"],
        "unverified": [],
        "profile": "cpu",
        "probe_rc": 0,
        "probe_lines": [
            "ok         embeddings           0.05s  sentence-transformers/all-MiniLM-L6-v2 384d",
            "ok         transcribe_diarize   1.20s  1 segments, 1 speaker turns",
        ],
    }
    base.update(state)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "docker").write_text(FAKE_DOCKER)
    if nvidia is not None:
        (bindir / "nvidia-smi").write_text(f"#!/bin/bash\nprintf '%s' '{nvidia}'\n")
    for f in bindir.iterdir():
        f.chmod(0o755)
    (tmp_path / "model.json").write_text(
        json.dumps(
            [
                {"name": "ot-engine-1", "project": "p", "service": "ot-engine"},
                {"name": "backend-1", "project": "p", "service": "backend"},
            ]
        )
        if backend
        else json.dumps([{"name": "ot-engine-1", "project": "p", "service": "ot-engine"}])
    )
    (tmp_path / "state.json").write_text(json.dumps(base))
    env = {k: v for k, v in os.environ.items() if k != "COMPOSE_PROJECT_NAME"}
    # An empty PATH tail keeps a real nvidia-smi on the host from answering when none is faked.
    env.update(
        PATH=f"{bindir}:{env['PATH']}",
        FAKE_DOCKER_MODEL=str(tmp_path / "model.json"),
        FAKE_ENGINE_STATE=str(tmp_path / "state.json"),
    )
    return subprocess.run(
        ["bash", str(SCRIPT), "--project", "p"], capture_output=True, text=True, env=env, timeout=60
    )


def test_a_ready_verified_cpu_engine_passes(tmp_path):
    proc = _run(tmp_path)
    assert proc.returncode == 0, proc.stderr


def test_a_restarted_engine_fails(tmp_path):
    proc = _run(tmp_path, restarts=2)
    assert proc.returncode == 1 and "restart" in proc.stderr


def test_an_engine_that_is_not_ready_fails(tmp_path):
    proc = _run(tmp_path, ready=False)
    assert proc.returncode == 1 and "not ready" in proc.stderr


def test_an_unverified_set_fails_by_name(tmp_path):
    proc = _run(tmp_path, unverified=["embed"])
    assert proc.returncode == 1 and "embed" in proc.stderr


def test_a_gpu_profile_with_no_resident_process_fails(tmp_path):
    proc = _run(tmp_path, profile="auto", nvidia="999, 100\n")
    assert proc.returncode == 1 and "device memory" in proc.stderr


def test_a_gpu_profile_with_a_resident_engine_pid_passes(tmp_path):
    proc = _run(tmp_path, profile="auto", nvidia="4242, 512\n")
    assert proc.returncode == 0, proc.stderr


def test_a_broken_role_fails_the_smoke_and_names_itself_with_the_engines_text(tmp_path):
    proc = _run(
        tmp_path,
        probe_rc=1,
        probe_lines=[
            "ok         rerank               0.10s  m",
            "failed     embeddings           http_503  3.02s  Embedding server answered 503: "
            "unavailable: loading embed-minilm-l6: out of device memory while loading",
        ],
    )
    assert proc.returncode == 1
    assert "embeddings" in proc.stderr and "out of device memory while loading" in proc.stderr
    assert "rerank" not in proc.stderr, "a role that answered is not blamed"


def test_the_role_probe_runs_strict_with_the_fixture_audio_in_the_backend_container(tmp_path):
    proc = _run(tmp_path)
    assert proc.returncode == 0, proc.stderr
    args = (tmp_path / "state.json.args").read_text(encoding="utf-8")
    assert args.startswith("backend-1 python -m app.scripts.engine_role_probe")
    assert "--strict" in args and "--audio" in args


def test_a_probe_that_exits_0_having_called_no_role_cannot_pass(tmp_path):
    proc = _run(tmp_path, probe_lines=[])
    assert proc.returncode == 1 and "called nothing" in proc.stderr


def test_a_stack_with_no_backend_container_is_not_measured_never_a_pass(tmp_path):
    proc = _run(tmp_path, backend=False)
    assert proc.returncode == 4 and "backend" in proc.stderr


def test_an_unresolvable_project_is_not_measured_never_a_pass(tmp_path):
    (tmp_path / "bin").mkdir()
    bindir = tmp_path / "bin"
    (bindir / "docker").write_text(FAKE_DOCKER)
    (bindir / "docker").chmod(0o755)
    (tmp_path / "model.json").write_text("[]")
    (tmp_path / "state.json").write_text("{}")
    env = {k: v for k, v in os.environ.items() if k != "COMPOSE_PROJECT_NAME"}
    env.update(
        PATH=f"{bindir}:{env['PATH']}",
        FAKE_DOCKER_MODEL=str(tmp_path / "model.json"),
        FAKE_ENGINE_STATE=str(tmp_path / "state.json"),
    )
    proc = subprocess.run(
        ["bash", str(SCRIPT), "--project", "none"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert proc.returncode == 4, (proc.returncode, proc.stderr)


def test_the_pre_merge_gate_runs_the_smoke_before_every_suite_and_aborts_on_any_failure():
    """The engine is in every stack, so NOT MEASURED (4) is a gate failure, and a broken engine
    ends the run before the suites that would wait 900 s per test on it."""
    source = (REPO / "scripts" / "test" / "run-integration-tests.sh").read_text(encoding="utf-8")
    call = source.index('engine-smoke.sh" || engine_smoke_rc=$?')
    window = source[call : call + 1200]

    assert call < source.index('run_phase_watching_skips "Unit/API suite"')
    assert call < source.index('run_phase_watching_skips "Integration-marked tests"')
    assert "exit 1" in window, "a failed smoke must abort the run"
    assert "SKIPPED_PHASES" not in window, "an absent engine must not be filed as a skip"
    assert "== 4" not in window, "exit 4 must not get its own lenient branch"
    assert source.count('scripts/engine/engine-smoke.sh" ||') == 1, (
        "one smoke per run, not a second after the GPU phase"
    )


def test_the_dev_gate_smokes_the_engine_first_and_does_not_start_the_phases_that_need_it():
    source = (REPO / "scripts" / "test" / "run-dev-tests.sh").read_text(encoding="utf-8")
    phase = (REPO / "scripts" / "lib" / "engine-smoke-phase.sh").read_text(encoding="utf-8")
    smoke = source.index("engine_smoke_phase ||")

    assert smoke < source.index('run_phase "backend (run-integration-tests.sh')
    assert smoke < source.index('run_phase "e2e (run-e2e.sh, full suite)"')
    assert source.count("! $ENGINE_SMOKE_FAILED") == 2, "backend and e2e both wait on the smoke"
    assert '"$REPO_ROOT/scripts/engine/engine-smoke.sh"' in phase
    assert "OT_ENGINE_SMOKE_AT_ENTRY=parent" in phase
    assert "OT_ENGINE_SMOKE_AT_ENTRY" in (
        REPO / "scripts" / "test" / "run-integration-tests.sh"
    ).read_text(encoding="utf-8"), "the integration gate must honour the wrapper's marker"
