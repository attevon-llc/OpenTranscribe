"""``opentr.sh bench``'s stack follows BENCH_DIAR_ENGINE: sidecar by default, the engine on request."""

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
        'bench_stack_env; echo "COMPOSE=$BENCH_COMPOSE"; echo "ENGINE_GPU=${ENGINE_GPU_DEVICE_ID:-}"'
    )
    return subprocess.run(
        ["bash", "-c", script],
        env={"PATH": "/usr/bin:/bin", "OT_ENGINE_SECRET_FILE": str(tmp_path / "secret"), **env},
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_default_is_the_sidecar_stack(tmp_path):
    out = _compose(tmp_path)
    assert out.returncode == 0, out.stderr
    assert "docker-compose.diar-native.yml" in out.stdout
    assert "docker-compose.engine" not in out.stdout


def test_the_engine_selection_loads_the_engine_on_the_bench_card_and_makes_its_secret(tmp_path):
    out = _compose(tmp_path, BENCH_DIAR_ENGINE="engine", GPU_DEVICE_ID="2")
    assert out.returncode == 0, out.stderr
    assert "-f docker-compose.engine.yml -f docker-compose.engine-gpu.yml" in out.stdout
    assert "diar-native" not in out.stdout
    assert "ENGINE_GPU=2" in out.stdout
    assert (tmp_path / "secret").read_text().strip(), "the secret exists before the stack starts"


def test_the_engine_selection_refuses_a_forbidden_card_and_a_typo(tmp_path):
    forbidden = _compose(tmp_path, BENCH_DIAR_ENGINE="engine", GPU_DEVICE_ID="0")
    assert forbidden.returncode == 2 and "OT_FORBIDDEN_GPUS" in forbidden.stdout
    assert _compose(tmp_path, BENCH_DIAR_ENGINE="enigne").returncode == 2
