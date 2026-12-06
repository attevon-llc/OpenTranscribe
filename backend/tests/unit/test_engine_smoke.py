"""scripts/engine-smoke.sh: each of its claims can fail alone, and nothing resolvable is NOT MEASURED.

Runs the real script against a fake `docker` (compose-label listing plus `exec`/`inspect`/`top`)
and a fake `nvidia-smi`. Not covered: a real engine, real device memory.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "engine-smoke.sh"

FAKE_DOCKER = r"""#!/usr/bin/env python3
import json, os, sys
cs = json.load(open(os.environ["FAKE_DOCKER_MODEL"]))
st = json.load(open(os.environ["FAKE_ENGINE_STATE"]))
a = sys.argv[1:]
if a[0] == "ps":
    proj = [x.split("=", 2)[2] for x in a if x.startswith("label=com.docker.compose.project=")]
    rows = [c for c in cs if not proj or c["project"] == proj[0]]
    fmt = a[a.index("--format") + 1] if "--format" in a else ""
    for c in rows:
        if "-q" in a:
            print(c["name"])
        elif "\t" in fmt:
            print("\t".join([c["name"], c["project"], c["service"], "running", "/w", ""]))
        else:
            print(c["service"], c["name"])
elif a[0] == "inspect" and "RestartCount" in " ".join(a):
    print(st["restarts"])
elif a[0] == "inspect":
    print("[{}]")
elif a[0] == "top":
    print("PID\n4242")
elif a[0] == "exec":
    rest = a[2:]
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


def _run(
    tmp_path: Path, *, nvidia: str | None = "", **state: object
) -> subprocess.CompletedProcess[str]:
    base = {
        "restarts": 0,
        "ready": True,
        "sets": ["diarize", "embed"],
        "unverified": [],
        "profile": "cpu",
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
        json.dumps([{"name": "ot-engine-1", "project": "p", "service": "ot-engine"}])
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


def test_the_pre_merge_gate_fails_on_any_engine_smoke_exit_and_never_skips_it():
    """The engine is in every stack, so NOT MEASURED (4) is a gate failure (was issue #669's
    "expected sidecar" rule, which no longer has a "not expected" branch)."""
    source = (REPO / "scripts" / "run-integration-tests.sh").read_text(encoding="utf-8")
    start = source.index('engine-smoke.sh" || engine_smoke_rc=$?')
    window = source[start : start + 700]

    assert 'FAILED_PHASES+=("engine readiness and residency")' in window
    assert "SKIPPED_PHASES" not in window, "an absent engine must not be filed as a skip"
    assert "== 4" not in window, "exit 4 must not get its own lenient branch"
