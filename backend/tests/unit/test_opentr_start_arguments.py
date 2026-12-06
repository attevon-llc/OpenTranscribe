"""``opentr.sh start`` must not start a stack for an argument it does not understand.

``start_app`` took its first argument as the environment unchecked, so ``./opentr.sh start
--help`` ran with ENVIRONMENT=--help and brought up the live dev stack. Every case here runs
the real script with a ``docker`` stub that records any call, so a regression shows as a
docker invocation rather than as a started stack.
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


def _run_start(tmp_path: Path, *args: str) -> tuple[int, str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "docker-calls"
    docker = bin_dir / "docker"
    # `docker info` (the daemon check every command runs) succeeds and is not recorded; any
    # other call is what starting a stack would look like.
    docker.write_text(
        f'#!/bin/bash\n[ "$1" = info ] && exit 0\necho "$*" >> "{calls}"\nexit 1\n',
        encoding="utf-8",
    )
    docker.chmod(docker.stat().st_mode | stat.S_IEXEC)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "OPENTR_NO_ENV_LINK": "1",
    }
    proc = subprocess.run(
        ["bash", str(ROOT / "opentr.sh"), "start", *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=ROOT,
        timeout=60,
    )
    called = calls.read_text(encoding="utf-8") if calls.exists() else ""
    return proc.returncode, proc.stdout + proc.stderr, called


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_start_help_prints_usage_and_touches_no_docker(tmp_path: Path, flag: str):
    rc, output, docker_calls = _run_start(tmp_path, flag)

    assert rc == 0, output
    assert "start [dev|prod]" in output
    assert docker_calls == "", f"start {flag} invoked docker: {docker_calls}"


def test_an_unknown_environment_is_refused_before_docker(tmp_path: Path):
    rc, output, docker_calls = _run_start(tmp_path, "staging")

    assert rc == 2, output
    assert "Unknown environment: staging" in output
    assert docker_calls == ""
