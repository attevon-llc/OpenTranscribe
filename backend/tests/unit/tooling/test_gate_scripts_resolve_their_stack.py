"""The gate scripts (STK2 / plan P2) resolve the stack they test before they act on it.

Resolution itself is tested in ``test_stack_target.py``; these tests run the REAL scripts against
a fake ``docker`` and pin the behaviour that was wrong: a script that carried on against
"whatever listens on the stock ports" when no stack could be resolved.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from tests.unit.tooling.test_stack_target import FAKE_DOCKER
from tests.unit.tooling.test_stack_target import mk

REPO = Path(__file__).resolve().parents[4]
SCRIPTS = REPO / "scripts"


def _env(tmp_path: Path, containers: list[dict]) -> dict[str, str]:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    (bindir / "docker").write_text(FAKE_DOCKER)
    (bindir / "docker").chmod(0o755)
    (tmp_path / "model.json").write_text(json.dumps({"containers": containers}))
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COMPOSE_", "POSTGRES_"))}
    env.update(
        PATH=f"{bindir}{os.pathsep}{os.environ['PATH']}",
        FAKE_DOCKER_LOG=str(tmp_path / "log"),
        FAKE_DOCKER_MODEL=str(tmp_path / "model.json"),
    )
    return env


def _run(args: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, env=env, capture_output=True, text=True, timeout=60, check=False)


@pytest.mark.unit
def test_run_dev_tests_refuses_when_no_stack_resolves(tmp_path: Path) -> None:
    result = _run(
        [str(SCRIPTS / "test" / "run-dev-tests.sh"), "--backend-only", "--no-overlays"],
        _env(tmp_path, []),
    )
    assert result.returncode == 3, result.stdout + result.stderr
    assert "could not resolve the stack to test" in result.stderr
    assert "NO_PROJECT(20)" in result.stderr


@pytest.mark.unit
def test_run_dev_tests_resolves_before_it_sources_the_overlay_library() -> None:
    text = (SCRIPTS / "test" / "run-dev-tests.sh").read_text(encoding="utf-8")
    assert text.index("dev_tests_resolve_stack\n") < text.index(
        'source "$REPO_ROOT/scripts/lib/dev-test-overlays.sh"'
    )
    assert "st_target" in (SCRIPTS / "lib" / "dev-test-stack.sh").read_text(encoding="utf-8")


@pytest.mark.unit
def test_the_gate_scripts_hold_no_stock_port_default() -> None:
    for rel in (
        "test/run-dev-tests.sh",
        "test/run-integration-tests.sh",
        "test/gpu-scale-smoke.sh",
    ):
        code = "\n".join(
            ln
            for ln in (SCRIPTS / rel).read_text(encoding="utf-8").splitlines()
            if not ln.lstrip().startswith("#")
        )
        assert not re.search(r"PORT[:=-]+\"?51(?:7[3-9]|8\d|90)", code), rel


@pytest.mark.unit
def test_run_mutation_tests_probes_the_observed_postgres_and_redis_ports() -> None:
    code = (SCRIPTS / "test" / "run-mutation-tests.sh").read_text(encoding="utf-8")
    lib = (SCRIPTS / "lib" / "mutation-stack.sh").read_text(encoding="utf-8")
    assert "mutation_check_stack" in code
    assert "st_target" in lib and "schema-head" in lib
    assert not re.search(r"port_open\s+51\d\d", code + lib)


GPU_GATE = SCRIPTS / "test" / "run-diarization-gpu-tests.sh"

#: Records each call and succeeds: no unit test may build or run the engine's real tests (a
#: real cargo here compiles the CUDA crates and puts a test process on a card).
_FAKE_TOOL = """#!/bin/bash
echo "$(basename "$0") $*" >> "$FAKE_TOOL_LOG"
exit 0
"""


def _gpu_gate(*args: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(GPU_GATE), *args],
        capture_output=True,
        text=True,
        env={**os.environ, **env},
        timeout=60,
        check=False,
    )


@pytest.mark.unit
def test_the_diarization_gpu_gate_refuses_host_card_0() -> None:
    result = _gpu_gate("--gpu", "0", "--dry-run")
    assert result.returncode == 2, result.stdout + result.stderr
    assert "unrelated work" in result.stderr


@pytest.mark.unit
def test_the_diarization_gpu_gate_names_one_card_in_pci_order_for_every_cargo_step(
    tmp_path: Path,
) -> None:
    models = tmp_path / "speakrs" / "rev"
    models.mkdir(parents=True)
    result = _gpu_gate("--gpu", "2", "--models-dir", str(models), "--dry-run")
    assert result.returncode == 0, result.stdout + result.stderr
    steps = [ln for ln in result.stdout.splitlines() if ln.startswith("=== ")]
    gpu_steps = [s for s in steps if s.startswith("=== [engine-gpu] ")]
    cpu_steps = [s for s in steps if s.startswith("=== [engine-models] ")]
    assert len(gpu_steps) + len(cpu_steps) == len(steps)
    assert [s.split(" ")[2] for s in gpu_steps[:2]] == ["real_device", "models_cuda"]
    assert cpu_steps[0].split(" ")[2] == "models_cpu"
    for step in gpu_steps:
        assert "CUDA_DEVICE_ORDER=PCI_BUS_ID" in step and "CUDA_VISIBLE_DEVICES=2 " in step
        assert "OT_ENGINE_TEST_GPU_ORDINAL=0" in step
    for step in cpu_steps:
        assert "CUDA_VISIBLE_DEVICES= " in step
    assert f"OT_ENGINE_TEST_MODELS={models} " in gpu_steps[1]
    assert f"OT_ENGINE_TEST_MODELS={models} " in cpu_steps[0]
    assert "--include-ignored" in gpu_steps[1]


@pytest.mark.unit
def test_the_diarization_gpu_gate_measures_nothing_without_a_models_directory(
    tmp_path: Path,
) -> None:
    """No speakrs set: its steps are NOT RUN, cargo never sees them, and the run fails."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for tool in ("cargo", "nvidia-smi"):
        (bindir / tool).write_text(_FAKE_TOOL)
        (bindir / tool).chmod(0o755)
    log = tmp_path / "calls"
    env = {k: v for k, v in os.environ.items() if not k.startswith("OT_")}
    env.update(
        PATH=f"{bindir}{os.pathsep}{os.environ['PATH']}",
        FAKE_TOOL_LOG=str(log),
        MODEL_CACHE_DIR=str(tmp_path),
        CARGO_TARGET_DIR=str(tmp_path / "target"),
    )
    result = subprocess.run(
        ["bash", str(GPU_GATE), "--models-dir", str(tmp_path / "absent")],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    for name in ("models_cuda (ot-engine-diar)", "models_cpu (ot-engine-diar)"):
        assert f"NOT RUN: {name} needs OT_SPEAKRS_MODEL_DIR" in result.stderr
    calls = log.read_text() if log.exists() else ""
    assert "cargo " in calls, "the steps that need no models must still run (here: the fake)"
    assert "ot-engine-diar" not in calls


@pytest.mark.unit
def test_gpu_scale_smoke_stops_as_not_measured_when_no_stack_resolves(tmp_path: Path) -> None:
    result = _run(
        [str(SCRIPTS / "test" / "gpu-scale-smoke.sh"), "--check-only"], _env(tmp_path, [])
    )
    assert result.returncode == 4, result.stdout + result.stderr
    assert "no stack resolved" in result.stderr


@pytest.mark.unit
def test_gpu_scale_smoke_uses_the_observed_flower_port_of_the_resolved_project(
    tmp_path: Path,
) -> None:
    env = _env(
        tmp_path,
        [
            mk("otfresh-g-backend-1", "otfresh-g", "backend", "127.0.0.1:6174->8080/tcp"),
            mk("otfresh-g-flower-1", "otfresh-g", "flower", "127.0.0.1:6175->5555/tcp"),
        ],
    )
    # No Flower answers: a fake curl records WHERE the script looked and fails. A real curl reached
    # whatever listened on 6175 of the host (another stack of the pipeline), so the script went on
    # and never named the port.
    curl_log = tmp_path / "curl.log"
    curl = Path(env["PATH"].split(os.pathsep)[0]) / "curl"
    curl.write_text('#!/bin/bash\necho "$*" >> "$FAKE_CURL_LOG"\nexit 22\n')
    curl.chmod(0o755)
    env.update(
        FLOWER_REFRESH_ATTEMPTS="1", FLOWER_REFRESH_INTERVAL="0", FAKE_CURL_LOG=str(curl_log)
    )
    result = _run(
        [str(SCRIPTS / "test" / "gpu-scale-smoke.sh"), "--fresh", "g", "--check-only"], env
    )
    assert result.returncode == 4, result.stdout + result.stderr
    looked = curl_log.read_text()
    assert "http://127.0.0.1:6175/" in looked
    assert "5175" not in looked + result.stdout + result.stderr
    assert "6175" in result.stdout + result.stderr
