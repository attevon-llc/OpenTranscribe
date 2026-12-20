"""scripts/test/smoke-on-built.sh: start a fresh stack, run the smoke, always destroy with --keep-images."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from tests.unit.tooling._pipeline_pkg import ROOT

SCRIPT = ROOT / "scripts/test/smoke-on-built.sh"
OFFSETS = {"2b": ("smoke-b", 800), "2c": ("smoke-c", 900), "2d": ("smoke-d", 1000)}


def _run(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(SCRIPT), *args],
        cwd=ROOT,
        env=dict(os.environ, **(env or {})),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_dry_run_prints_start_smoke_and_destroy_with_the_registry_offset() -> None:
    for mode, (block, offset) in OFFSETS.items():
        out = _run(mode, "v9.9.9", "--dry-run").stdout.splitlines()
        assert len(out) == 3, out
        start, smoke, destroy = out
        assert f"start dev --fresh {block} --port-offset {offset} --local-images v9.9.9" in start
        assert f"--fresh {block}" in smoke
        assert destroy.endswith(f"fresh-destroy {block} --yes --keep-images")


def test_each_mode_runs_its_own_smoke_and_profile() -> None:
    assert "gpu-scale-smoke.sh" in _run("2b", "v1", "--dry-run").stdout
    assert "--gpu-scale" in _run("2b", "v1", "--dry-run").stdout
    assert "engine-smoke.sh" in _run("2c", "v1", "--dry-run").stdout
    lite = _run("2d", "v1", "--dry-run").stdout
    assert "lite-smoke.sh" in lite and "--lite" in lite


def test_the_granted_cards_reach_the_gpu_scale_stack() -> None:
    out = _run("2b", "v1", "--dry-run", env={"OT_PIPELINE_GPU_CARDS": "1 2"}).stdout
    assert "ENGINE_GPU_DEVICE_IDS=1,2" in out


def test_misuse_exits_2() -> None:
    assert _run("2z", "v1").returncode == 2
    assert _run("2b").returncode == 2


def test_a_failing_smoke_still_destroys_and_its_code_is_returned(tmp_path: Path) -> None:
    log = tmp_path / "calls.log"
    fake = tmp_path / "opentr.sh"
    fake.write_text(f'#!/bin/bash\necho "$@" >> {log}\n', encoding="utf-8")
    fake.chmod(0o755)
    # a smoke that fails with 4 is stood in for by a lite-smoke that cannot find any stack
    result = _run(
        "2d",
        "v1",
        env={"OT_SMOKE_OPENTR": str(fake), "COMPOSE_PROJECT_NAME": "does-not-exist"},
    )
    calls = log.read_text(encoding="utf-8").splitlines()
    assert calls[0].startswith("start dev --fresh smoke-d")
    assert calls[-1] == "fresh-destroy smoke-d --yes --keep-images"
    assert result.returncode != 0
