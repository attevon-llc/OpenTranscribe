"""Tests for ``scripts/guards/dockerfile-build-check.sh`` with a fake ``docker`` on PATH."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "guards" / "dockerfile-build-check.sh"
_BASH = "/bin/bash"


def _bin_dir(bin_dir: Path) -> None:
    """A PATH holding only the tools the script uses, so a real ``docker`` is never found."""
    bin_dir.mkdir()
    for tool in ("uname", "dirname", "grep"):
        (bin_dir / tool).symlink_to(shutil.which(tool) or f"/usr/bin/{tool}")


def _fake_docker(bin_dir: Path, body: str) -> None:
    _bin_dir(bin_dir)
    docker = bin_dir / "docker"
    docker.write_text(f"#!/bin/bash\n{body}\n", encoding="utf-8")
    docker.chmod(docker.stat().st_mode | stat.S_IXUSR)


def _run(bin_dir: Path) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PATH": str(bin_dir)}
    return subprocess.run(
        [_BASH, str(_SCRIPT)], capture_output=True, text=True, check=False, env=env
    )


@pytest.mark.unit
def test_a_finding_from_the_check_fails_the_hook(tmp_path: Path) -> None:
    _fake_docker(
        tmp_path / "bin",
        'case "$1" in info) exit 0 ;; esac\n'
        "echo \"WARNING: UndefinedVar - Usage of undefined variable '\\$CFLAGS'\"; exit 1",
    )
    result = _run(tmp_path / "bin")
    assert result.returncode != 0
    assert "UndefinedVar" in result.stdout + result.stderr


@pytest.mark.unit
def test_a_clean_check_passes_and_runs_bake_check_for_the_host_arch(tmp_path: Path) -> None:
    log = tmp_path / "args.log"
    _fake_docker(
        tmp_path / "bin",
        f'case "$1" in info) exit 0 ;; esac\necho "$@" > {log}\necho "Check complete, no warnings found."',
    )
    assert _run(tmp_path / "bin").returncode == 0
    args = log.read_text(encoding="utf-8")
    assert "buildx bake" in args
    assert "--call=check" in args
    assert "scripts/build/docker-bake.hcl" in args
    assert "linux/amd64" in args or "linux/arm64" in args


@pytest.mark.unit
def test_missing_docker_is_not_measured_exit_3(tmp_path: Path) -> None:
    _bin_dir(tmp_path / "empty")
    result = _run(tmp_path / "empty")
    assert result.returncode == 3
    assert "docker" in result.stderr.lower()
