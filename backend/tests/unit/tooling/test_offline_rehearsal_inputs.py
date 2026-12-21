"""Scenario O runs the release's own images, offline (D-053, W2 and W3).

The real ``test-offline-install.sh`` is sourced from a scratch tree whose package builder is a stub
that logs the environment it was started with, against a fake ``docker`` that records each helper
container's arguments and script. Nothing is built, loaded or started.

* W2: nothing set ``OT_IMAGE_TAG``, so the package saved and ran ``:latest`` (a November backend), not
  the images under test.
* W3: ``INCLUDE_PASSWORD_BLOCKLIST`` defaults to true: about a million requests to the internet for
  hours, beyond the leg's 7200 s timeout and against the no-internet-before-publish rule.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]

#: The package builder stand-in: logs what the rehearsal hands it, builds nothing.
_BUILD_STUB = """#!/bin/bash
{ echo "blocklist=${INCLUDE_PASSWORD_BLOCKLIST:-<unset>}"; echo "tag=${OT_IMAGE_TAG:-<unset>}"; \
  echo "args=$*"; } > "$BUILD_LOG"
"""

#: Records each `docker run`: its argv on one line, its `bash -c` script in run-<n>.sh and the
#: INITIAL_ADMIN_PASSWORD its environment carried (what `-e INITIAL_ADMIN_PASSWORD` hands on).
_DOCKER = """#!/bin/bash
echo "$*" >> "$DOCKER_LOG"
if [ "$1" = run ]; then
  n=$(ls "$DOCKER_RUNS" | wc -l)
  printf '%s' "${@: -1}" > "$DOCKER_RUNS/run-$n.sh"
  printf '%s' "${INITIAL_ADMIN_PASSWORD:-}" > "$DOCKER_ENV/env-$n"
fi
exit 0
"""


def _scratch(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    repo = tmp_path / "repo"
    tests_dir = repo / "scripts" / "release-tests"
    tests_dir.mkdir(parents=True)
    shutil.copy(REPO_ROOT / "scripts/release-tests/test-offline-install.sh", tests_dir)
    (tests_dir / "lib").symlink_to(REPO_ROOT / "scripts/release-tests/lib")
    (repo / "scripts" / "lib").symlink_to(REPO_ROOT / "scripts/lib")
    build = repo / "scripts" / "build" / "build-offline-package.sh"
    build.parent.mkdir()
    build.write_text(_BUILD_STUB)
    build.chmod(0o755)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(_DOCKER)
    (bin_dir / "docker").chmod(0o755)
    runs = tmp_path / "runs"
    test_root = runs / "ot-reltest-o-unit"
    (test_root / "install").mkdir(parents=True)
    (tmp_path / "docker-runs").mkdir()
    (tmp_path / "docker-env").mkdir()
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "OT_TEST_RUNS_DIR": str(runs),
        "TEST_ROOT": str(test_root),
        "GR_OWNERS_DIR": str(tmp_path / "owners"),
        "GR_OWNED_STAMP": str(tmp_path / "owned-stamp"),
        "GR_REPO_ROOT": str(repo),
        "OT_RELEASE_TEST_YES": "1",
        "BUILD_LOG": str(tmp_path / "build.log"),
        "DOCKER_LOG": str(tmp_path / "docker.log"),
        "DOCKER_RUNS": str(tmp_path / "docker-runs"),
        "DOCKER_ENV": str(tmp_path / "docker-env"),
        "OFFLINE_MODEL_CACHE_SOURCE": str(tmp_path / "cache"),
    }
    return repo, env


def _run(repo: Path, env: dict[str, str], body: str) -> subprocess.CompletedProcess[str]:
    script = (
        f'source "{repo}/scripts/release-tests/test-offline-install.sh"; '
        "oi_compose_plugin() { echo /bin/true; }; "
        f"{body}"
    )
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        timeout=120,
    )


@pytest.mark.unit
def test_the_package_build_gets_the_release_tag(tmp_path: Path) -> None:
    repo, env = _scratch(tmp_path)
    proc = _run(repo, {**env, "OT_IMAGE_TAG": "v9.9.9"}, "DO_BUILD=1; phase_01_build_package")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    build = (tmp_path / "build.log").read_text().splitlines()
    assert "tag=v9.9.9" in build, build


@pytest.mark.unit
def test_the_package_build_skips_the_breached_password_list(tmp_path: Path) -> None:
    repo, env = _scratch(tmp_path)
    env = {**env, "OT_IMAGE_TAG": "v9.9.9", "INCLUDE_PASSWORD_BLOCKLIST": "true"}
    proc = _run(repo, env, "DO_BUILD=1; phase_01_build_package")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    build = (tmp_path / "build.log").read_text().splitlines()
    assert "blocklist=false" in build, build


@pytest.mark.unit
@pytest.mark.parametrize("tag", ["", "latest"])
def test_a_build_without_the_release_tag_is_refused_before_building(
    tmp_path: Path, tag: str
) -> None:
    repo, env = _scratch(tmp_path)
    proc = _run(repo, {**env, "OT_IMAGE_TAG": tag}, "DO_BUILD=1; phase_01_build_package")
    assert proc.returncode != 0, proc.stdout
    assert not (tmp_path / "build.log").exists(), "the package was built from :latest"
    assert "OT_IMAGE_TAG" in proc.stdout + proc.stderr
