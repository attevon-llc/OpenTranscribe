"""``opentr.sh bench``'s stack always runs the engine: no sidecar files, no selector variable."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]


def _compose(tmp_path: Path, **env: str) -> subprocess.CompletedProcess[str]:
    script = (
        f'cd "{ROOT}"; resolve_diar_native_models_dir() {{ :; }}; '
        "source scripts/lib/engine-overlay.sh; source scripts/lib/bench-stack.sh; "
        'bench_stack_env; echo "COMPOSE=$BENCH_COMPOSE"; echo "ENGINE_GPU=${ENGINE_GPU_DEVICE_ID:-}"; '
        'echo "SIDECAR_VARS=${DIAR_NATIVE_GPU:-}${DIAR_NATIVE_IMAGE:-}"'
    )
    return subprocess.run(
        ["bash", "-c", script],
        env={"PATH": "/usr/bin:/bin", "OT_ENGINE_SECRET_FILE": str(tmp_path / "secret"), **env},
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_bench_stack_carries_the_engine_gpu_file_and_no_sidecar_or_engine_overlay(tmp_path):
    out = _compose(tmp_path, GPU_DEVICE_ID="2")
    assert out.returncode == 0, out.stderr
    files = out.stdout.split("COMPOSE=")[1].splitlines()[0].split()
    assert "deploy/compose/docker-compose.engine-gpu.yml" in files
    assert "docker-compose.engine.yml" not in files
    assert not [f for f in files if "diar-native" in f]
    assert "ENGINE_GPU=2" in out.stdout
    assert "SIDECAR_VARS=\n" in out.stdout, "DIAR_NATIVE_GPU / DIAR_NATIVE_IMAGE are gone"
    assert (tmp_path / "secret").read_text().strip(), "the secret exists before the stack starts"


def test_the_engine_card_defaults_to_the_bench_worker_card(tmp_path):
    out = _compose(tmp_path)
    assert out.returncode == 0, out.stderr
    assert "ENGINE_GPU=1" in out.stdout


def test_the_bench_stack_refuses_a_forbidden_card(tmp_path):
    forbidden = _compose(tmp_path, GPU_DEVICE_ID="0")
    assert forbidden.returncode == 2 and "OT_FORBIDDEN_GPUS" in forbidden.stdout


def test_there_is_no_engine_selector_variable_left():
    for path in (ROOT / "scripts/lib/bench-stack.sh", ROOT / "scripts/bench/run_benchmark.py"):
        assert "BENCH_DIAR_ENGINE" not in path.read_text(), path
