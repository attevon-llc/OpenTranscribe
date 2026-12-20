"""`./opentr.sh engine ... --fresh <name>` must run against that fresh project, in any argument order.

A fake ``docker`` records its environment and arguments, so the test sees exactly what the launcher
would have handed to compose and never reaches a real daemon.
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
FRESH_NAME = "a7-fresh-target"
_FAKE_DOCKER = """#!/bin/bash
{
  echo "PROJECT=${COMPOSE_PROJECT_NAME:-}"
  echo "ARGS=$*"
} >> "$FAKE_DOCKER_LOG"
exit 0
"""


@pytest.fixture
def fresh_state():
    """A minimal fresh deployment record under ``.fresh/`` (git-ignored), removed afterwards."""
    overlay_dir = REPO_ROOT / ".fresh"
    overlay_dir.mkdir(exist_ok=True)
    overlay = overlay_dir / f"{FRESH_NAME}.yml"
    overlay.write_text("services: {}\n", encoding="utf-8")
    yield overlay
    overlay.unlink(missing_ok=True)


def _run(tmp_path: Path, *args: str) -> list[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(_FAKE_DOCKER, encoding="utf-8")
    docker.chmod(docker.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "docker.log"
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE_DOCKER_LOG": str(log)}
    env.pop("COMPOSE_PROJECT_NAME", None)
    done = subprocess.run(
        [str(REPO_ROOT / "opentr.sh"), "engine", *args],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return log.read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize(
    "args",
    [
        ("--fresh", FRESH_NAME, "healthcheck", "--ready"),
        ("healthcheck", "--ready", "--fresh", FRESH_NAME),
        ("healthcheck", "--fresh", FRESH_NAME, "--ready"),
    ],
    ids=["fresh-first", "fresh-last", "fresh-middle"],
)
def test_the_engine_command_targets_the_fresh_project(tmp_path, fresh_state, args) -> None:
    calls = _run(tmp_path, *args)
    assert f"PROJECT=otfresh-{FRESH_NAME}" in calls
    call = next(line for line in calls if line.startswith("ARGS=") and "healthcheck" in line)
    assert f"-f .fresh/{FRESH_NAME}.yml" in call
    assert call.endswith("ot-engine healthcheck --ready")
    assert "--fresh" not in call


def test_without_fresh_the_default_project_is_used(tmp_path) -> None:
    calls = _run(tmp_path, "healthcheck", "--ready")
    assert "PROJECT=" in calls
    assert not any("otfresh" in line for line in calls)
