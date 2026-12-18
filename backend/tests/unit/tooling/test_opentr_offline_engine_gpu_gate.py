"""`scripts/ops/opentr-offline.sh` loads the engine's GPU reservation only where a GPU is usable.

The engine (`ot-engine`) is a service of `docker-compose.yml`, so every offline install runs it.
`deploy/compose/docker-compose.engine-gpu.yml` adds the device reservation: it joins the chain on a host where
`nvidia-smi -L` succeeds and never on a lite install (the CPU profile), and the offline overlay stays
the LAST `-f` so its settings win. Drives the REAL `build_compose_files` body through bash.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPT = REPO_ROOT / "scripts" / "ops" / "opentr-offline.sh"

pytestmark = pytest.mark.skipif(
    not SCRIPT.exists(), reason="scripts/ops/opentr-offline.sh not present in this checkout"
)


def _function_body(text: str, name: str) -> str:
    start = text.index(f"\n{name}() {{")
    end = text.index("\n}\n", start)
    return text[start : end + len("\n}\n")]


def _build(
    tmp_path: Path, *, deployment_mode: str | None, nvidia_smi: bool, overlay_present: bool = True
) -> str:
    """Run the real `build_compose_files` body against a throwaway install dir."""
    body = _function_body(SCRIPT.read_text(encoding="utf-8"), "build_compose_files")

    install_dir = tmp_path / "install"
    install_dir.mkdir()
    (install_dir / "docker-compose.yml").touch()
    (install_dir / "deploy/compose").mkdir(parents=True, exist_ok=True)
    (install_dir / "deploy/compose/docker-compose.offline.yml").touch()
    if overlay_present:
        (install_dir / "deploy/compose/docker-compose.engine-gpu.yml").touch()
    env_lines = [f"DEPLOYMENT_MODE={deployment_mode}"] if deployment_mode else []
    (install_dir / ".env").write_text("\n".join(env_lines) + "\n")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    # A stub in both cases, first on PATH: the host's real nvidia-smi must not decide the test.
    smi = bin_dir / "nvidia-smi"
    smi.write_text(f"#!/bin/bash\nexit {0 if nvidia_smi else 1}\n")
    smi.chmod(0o755)

    stubs = "\n".join(
        f"{name}() {{ :; }}" for name in ("print_info", "print_warning", "print_error")
    )
    script = f"""
set -e
INSTALL_DIR="{install_dir}"
ENGINE_GPU_COMPOSE_FILE="$INSTALL_DIR/deploy/compose/docker-compose.engine-gpu.yml"
BASE_COMPOSE_FILE="$INSTALL_DIR/docker-compose.yml"
OFFLINE_COMPOSE_FILE="$INSTALL_DIR/deploy/compose/docker-compose.offline.yml"
GPU_SCALE_COMPOSE_FILE="$INSTALL_DIR/deploy/compose/docker-compose.gpu-scale.yml"
{stubs}
{body}
build_compose_files false
echo "COMPOSE_FILES=$COMPOSE_FILES"
"""
    env = {"HOME": str(tmp_path), "PATH": f"{bin_dir}:/usr/bin:/bin"}
    result = subprocess.run(
        ["bash", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True, check=True
    )
    line = next(line for line in result.stdout.splitlines() if line.startswith("COMPOSE_FILES="))
    return line.partition("=")[2]


def test_a_full_install_with_a_gpu_loads_the_engine_reservation(tmp_path: Path):
    result = _build(tmp_path, deployment_mode="full", nvidia_smi=True)
    assert "deploy/compose/docker-compose.engine-gpu.yml" in result


def test_lite_never_loads_the_engine_reservation_even_with_a_gpu(tmp_path: Path):
    result = _build(tmp_path, deployment_mode="lite", nvidia_smi=True)
    assert "deploy/compose/docker-compose.engine-gpu.yml" not in result


def test_lite_mode_is_case_insensitive(tmp_path: Path):
    result = _build(tmp_path, deployment_mode="LITE", nvidia_smi=True)
    assert "deploy/compose/docker-compose.engine-gpu.yml" not in result


def test_no_nvidia_smi_means_the_engine_runs_cpu_only(tmp_path: Path):
    result = _build(tmp_path, deployment_mode="full", nvidia_smi=False)
    assert "deploy/compose/docker-compose.engine-gpu.yml" not in result


def test_a_package_without_the_overlay_file_does_not_name_a_missing_file(tmp_path: Path):
    result = _build(tmp_path, deployment_mode="full", nvidia_smi=True, overlay_present=False)
    assert "deploy/compose/docker-compose.engine-gpu.yml" not in result


def test_the_offline_compose_file_always_loads_last(tmp_path: Path):
    result = _build(tmp_path, deployment_mode="full", nvidia_smi=True)
    assert result.endswith("deploy/compose/docker-compose.offline.yml")
    body = _function_body(SCRIPT.read_text(encoding="utf-8"), "build_compose_files")
    assert body.rstrip().endswith('COMPOSE_FILES="$COMPOSE_FILES -f $OFFLINE_COMPOSE_FILE"\n}')
