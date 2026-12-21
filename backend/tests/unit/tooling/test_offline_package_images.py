"""What the offline packagers save, and how a digest-pinned image comes back on a clean host (D-053).

``scripts/lib/offline-common.sh`` is shared by ``build-offline-package.sh`` and
``build-windows-installer.sh``. These tests source it against a fake ``docker`` that logs every call,
so nothing is pulled, tagged or saved for real.

* W1: the engine's ``image: ${OT_ENGINE_IMAGE:-opentranscribe-engine:dev}`` line was taken as an image
  name; ``docker image inspect`` of that string failed and both package builds stopped.
* L2: ``docker save`` of ``repo:tag@sha256:...`` writes ``RepoTags: null`` and a classic-store
  ``docker load`` restores no tag and no repo digest (``docker load`` restores the tags the archive
  names: https://docs.docker.com/reference/cli/docker/image/load/), so compose could not resolve
  postgres, redis, opensearch or silo on a clean machine. The packagers now tag the pinned image by
  ID (https://docs.docker.com/reference/cli/docker/image/tag/, "Tag an image referenced by ID"), save
  that ``repo:tag`` (https://docs.docker.com/reference/cli/docker/image/save/) and drop the digest
  from the packaged compose file.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
COMMON = REPO_ROOT / "scripts" / "lib" / "offline-common.sh"
BASE_COMPOSE = REPO_ROOT / "docker-compose.yml"
PACKAGERS = (
    REPO_ROOT / "scripts" / "build" / "build-offline-package.sh",
    REPO_ROOT / "scripts" / "build" / "build-windows-installer.sh",
)
DIGEST = "sha256:" + "ab" * 32

#: Logs every call; `image inspect` answers an id for any reference, `tag`/`save` succeed.
_DOCKER = """#!/bin/bash
echo "$*" >> "$DOCKER_LOG"
case "$1 $2" in
  "image inspect") echo "sha256:feedface" ;;
esac
exit 0
"""


def _bash(script: str, tmp_path: Path, **env: str) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "docker").write_text(_DOCKER)
    (bin_dir / "docker").chmod(0o755)
    return subprocess.run(
        ["bash", "-c", f'set -euo pipefail; . "{COMMON}"; {script}'],
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "DOCKER_LOG": str(tmp_path / "docker.log"),
            **env,
        },
        timeout=60,
    )


def _images(compose: Path, tmp_path: Path) -> list[str]:
    proc = _bash(f'offline_infrastructure_images "{compose}"', tmp_path)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    return proc.stdout.split()


@pytest.mark.unit
def test_interpolated_image_lines_are_not_packaged(tmp_path: Path) -> None:
    compose = tmp_path / "compose.yml"
    compose.write_text(
        "services:\n"
        "  a:\n    image: postgres:17@" + DIGEST + "\n"
        '  b:\n    image: "redis:8"\n'
        "  e:\n    image: ${OT_ENGINE_IMAGE:-opentranscribe-engine:dev}\n"
        "  f:\n    image: $PLAIN_VAR\n"
        "  # image: commented:1\n"
    )
    assert _images(compose, tmp_path) == [f"postgres:17@{DIGEST}", "redis:8"]


@pytest.mark.unit
def test_every_literal_image_of_the_base_compose_file_is_packaged(tmp_path: Path) -> None:
    literal = {
        m.group(1).strip()
        for m in re.finditer(r"^\s*image:\s*(\S+)\s*$", BASE_COMPOSE.read_text(), re.M)
        if "$" not in m.group(1)
    }
    got = _images(BASE_COMPOSE, tmp_path)
    assert set(got) == literal and len(got) == len(literal), got
    assert not [i for i in got if "$" in i], got


@pytest.mark.unit
@pytest.mark.parametrize("packager", PACKAGERS, ids=lambda p: p.name)
def test_both_packagers_use_the_shared_extractor(packager: Path) -> None:
    body = packager.read_text()
    assert "offline_infrastructure_images docker-compose.yml" in body
    assert "extract_infrastructure_images" not in body, "a second extractor came back"
