"""Scenario H runs beside A, B and C, not after them (RH-2).

H binds no stock port (k3d `--no-lb`, `kubectl port-forward` to an ephemeral port) and creates a
uniquely named cluster, so nothing makes it wait for the stock-port scenarios. `65-rehearse.sh`
starts it (CPU, then GPU) as one background job in its own process group before Scenario A,
collects it with `wait <pid>` after Scenario C, replays its log in one block and records the same
two criteria. An interrupt sends SIGTERM to that process group, so H's own trap deletes its cluster.

The REAL stage runs in the scratch tree of `test_release_cold_model_download.py`; the scenario
scripts and the two installers are stubs that write markers, and every wait in them is bounded.
"""

from __future__ import annotations

import json
import re
import signal
import subprocess
import time
from pathlib import Path

import pytest

from tests.unit.tooling.test_release_cold_model_download import _WRITE_EVIDENCE
from tests.unit.tooling.test_release_cold_model_download import _rehearse
from tests.unit.tooling.test_release_cold_model_download import _scratch

pytestmark = pytest.mark.unit

#: Wait (bounded, 20 s) for a marker file; exit 1 if it never appears.
_WAIT_FOR = """
wait_for() {{ for _ in $(seq 1 200); do [[ -e "$1" ]] && return 0; sleep 0.1; done; return 1; }}
"""


def _exe(path: Path, body: str) -> None:
    path.write_text("#!/bin/bash\n" + _WAIT_FOR.format() + body, encoding="utf-8")
    path.chmod(0o755)


def _stage(tmp_path: Path, cpu_rc: int = 0) -> tuple[Path, Path]:
    """A scratch tree whose Scenario A only passes when H is already running beside it."""
    repo, markers = _scratch(tmp_path, _WRITE_EVIDENCE.format(run_rc=0, rc=0))
    tests_dir = repo / "scripts/release-tests"
    helm = repo / "deploy/helm/tests"
    _exe(
        tests_dir / "test-fresh-install.sh",
        f'[[ " $* " == *" --cleanup "* ]] && exit 0\n'
        f'wait_for {markers}/h-started || {{ echo "A: H never started beside me" >&2; exit 1; }}\n'
        f"touch {markers}/a-seen-h\nexit 0\n",
    )
    _exe(
        helm / "install-cpu.sh",
        f"touch {markers}/h-started\necho h-cpu-output-line\n"
        f"wait_for {markers}/a-seen-h || exit 1\nexit {cpu_rc}\n",
    )
    _exe(helm / "install-gpu.sh", "echo h-gpu-output-line\nexit 0\n")
    return repo, markers


def test_h_runs_beside_a_and_its_verdicts_are_recorded(tmp_path: Path) -> None:
    repo, _ = _stage(tmp_path)
    rc, criteria, stderr = _rehearse(repo)
    assert criteria["fresh-install"]["outcome"] == "pass", stderr
    assert criteria["helm-cpu-install"]["outcome"] == "pass", stderr
    assert criteria["helm-gpu-install"]["outcome"] == "pass", stderr
    assert rc == 0, stderr


def test_a_failed_h_install_still_fails_its_criterion(tmp_path: Path) -> None:
    """CONTROL: the rc must cross the background boundary, or every H would read as a pass."""
    repo, _ = _stage(tmp_path, cpu_rc=1)
    rc, criteria, stderr = _rehearse(repo)
    assert criteria["helm-cpu-install"]["outcome"] == "fail", stderr
    assert criteria["helm-gpu-install"]["outcome"] == "pass", stderr
    assert rc == 1, stderr


def test_h_log_is_replayed_in_one_block_after_scenario_c(tmp_path: Path) -> None:
    repo, _ = _stage(tmp_path)
    _, _, stderr = _rehearse(repo)
    lines = stderr.splitlines()
    c_start = next(i for i, line in enumerate(lines) if "Scenario C started" in line)
    h_line = re.compile(r"h-(cpu|gpu)-output-line|Scenario H( —|:| \((cpu|gpu)\) (started|done))")
    block = [i for i, line in enumerate(lines) if h_line.search(line)]
    assert block and block[0] > c_start, stderr
    assert block == list(range(block[0], block[-1] + 1)), (
        "H's log is not one contiguous block",
        [lines[i] for i in range(block[0], block[-1] + 1)],
    )
    cpu = next(i for i in block if "h-cpu-output-line" in lines[i])
    gpu = next(i for i in block if "h-gpu-output-line" in lines[i])
    assert cpu < gpu, "H runs CPU first, then GPU"


def test_an_interrupt_sends_sigterm_to_hs_process_group(tmp_path: Path) -> None:
    repo, markers = _stage(tmp_path)
    _exe(
        repo / "scripts/release-tests/test-fresh-install.sh",
        f'[[ " $* " == *" --cleanup "* ]] && exit 0\n'
        f"wait_for {markers}/h-started || exit 1\ntouch {markers}/a-running\n"
        f"wait_for {markers}/release-a\nexit 0\n",
    )
    # H's grandchild (the installer under rehearse_timed) handles TERM itself, as cluster.sh does.
    _exe(
        repo / "deploy/helm/tests/install-cpu.sh",
        f"trap 'touch {markers}/h-termed; exit 143' TERM\ntouch {markers}/h-started\n"
        f"for _ in $(seq 1 300); do sleep 0.1; done\ntouch {markers}/h-ran-out\nexit 0\n",
    )
    env = {
        "PATH": f"{repo.parent / 'bin'}:/usr/bin:/bin",
        "OT_TEST_RUNS_DIR": str(repo.parent / "test-runs"),
        "RELEASE_VERSION": "v9.9.9",
        "JSON_OUT": "true",
        "TO_BRANCH": "master",
        "OT_HELM_GPU_UUID": "GPU-test",
        "COLD_CACHE_ROOT": str(repo.parent / "coldcache"),
    }
    proc = subprocess.Popen(  # fixed argv: the stage under test in its scratch tree
        [str(repo / "scripts/release/65-rehearse.sh"), "v9.9.9"],
        cwd=repo,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        for _ in range(300):  # bounded: 30 s
            if (markers / "a-running").exists():
                break
            time.sleep(0.1)
        else:
            pytest.fail("Scenario A never started")
        proc.send_signal(signal.SIGTERM)
        (markers / "release-a").touch()  # bash runs the trap once the foreground scenario returns
        _, stderr = proc.communicate(timeout=30)
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.communicate(timeout=30)
    assert proc.returncode == 143, stderr
    assert (markers / "h-termed").exists(), f"H's process group never got SIGTERM:\n{stderr}"
    assert not (markers / "h-ran-out").exists()


def test_the_stage_json_still_carries_both_h_criteria(tmp_path: Path) -> None:
    repo, _ = _stage(tmp_path)
    _, criteria, _ = _rehearse(repo)
    assert {"helm-cpu-install", "helm-gpu-install"} <= set(criteria)
    assert json.dumps(criteria["helm-cpu-install"])
