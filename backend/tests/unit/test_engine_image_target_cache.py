"""The engine image's cargo target cache is keyed per source tree.

``engine/docker/Dockerfile`` keeps ``/src/engine/target`` in a BuildKit cache mount. A cache
mount's ``id`` defaults to its ``target`` (Docker docs, "RUN --mount=type=cache"), so with no
``id`` every checkout and worktree shared one target dir; cargo's mtime fingerprints of path
crates then trusted another tree's artifacts and the image shipped a stale crate (two engine
stack starts failed on it). The id is a build argument the two entry points fill with the
checkout's path, and an empty one fails the build rather than falling back to the shared cache.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
DOCKERFILE = ROOT / "engine" / "docker" / "Dockerfile"
COMPOSE = ROOT / "docker-compose.yml"
BUILD_SCRIPT = ROOT / "scripts" / "engine" / "engine-image-build.sh"


def _target_mounts() -> list[str]:
    text = re.sub(r"\\\n", " ", DOCKERFILE.read_text(encoding="utf-8"))
    return [m for m in re.findall(r"--mount=type=cache,[^ ]*", text) if "/src/engine/target" in m]


def test_the_target_cache_has_a_per_tree_id_and_a_lock() -> None:
    mounts = _target_mounts()
    assert len(mounts) == 1, mounts
    assert "id=${ENGINE_TARGET_CACHE_ID}" in mounts[0], mounts[0]
    assert "sharing=locked" in mounts[0], mounts[0]


def test_an_empty_cache_id_fails_the_build_instead_of_sharing() -> None:
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert re.search(r"^ARG ENGINE_TARGET_CACHE_ID=\"\"$", text, re.MULTILINE)
    assert 'test -n "${ENGINE_TARGET_CACHE_ID}"' in text


def test_compose_passes_a_path_derived_id() -> None:
    assert re.search(
        r"ENGINE_TARGET_CACHE_ID: \$\{ENGINE_TARGET_CACHE_ID:-engine-target-\$\{PWD\}\}",
        COMPOSE.read_text(encoding="utf-8"),
    )


def test_the_build_script_passes_the_checkouts_path() -> None:
    out = subprocess.run(
        [str(BUILD_SCRIPT), "--dry-run"], capture_output=True, text=True, check=True, timeout=30
    ).stdout
    assert f"ENGINE_TARGET_CACHE_ID=engine-target-{ROOT}" in out.split()
