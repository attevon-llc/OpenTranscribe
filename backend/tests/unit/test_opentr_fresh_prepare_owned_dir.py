"""``fresh_prepare_owned_dir`` creates a fresh deployment's bind-mount source before ``compose up``.

An absent bind-mount source is auto-created root-owned by dockerd the instant the container
starts, and the container user (uid 1000) then cannot write it. The fresh synonyms directory and
the fresh engine models directory both go through this helper. The real function body is
extracted from ``opentr.sh`` and run in bash with no ``docker`` on PATH.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from tests.unit.tooling._opentr_source import opentr_text

REPO_ROOT = Path(__file__).resolve().parents[3]
OPENTR = REPO_ROOT / "opentr.sh"

pytestmark = pytest.mark.skipif(
    not OPENTR.exists(), reason="opentr.sh not present in this checkout"
)


def _function_body(text: str, name: str) -> str:
    start = text.index(f"\n{name}() {{")
    end = text.index("\n}\n", start)
    return text[start : end + len("\n}\n")]


def _path_without_docker(tmp_path: Path) -> str:
    """Just the coreutils the helper needs, built from symlinks so `docker` (which commonly
    lives beside them in /usr/bin) is absent and `command -v docker` fails."""
    bin_dir = tmp_path / "no-docker-bin"
    bin_dir.mkdir(exist_ok=True)
    for tool in ("mkdir", "stat", "chown", "chmod"):
        real = shutil.which(tool)
        assert real, f"{tool} not found on the real PATH -- cannot build the test sandbox"
        link = bin_dir / tool
        if not link.exists():
            link.symlink_to(real)
    return str(bin_dir)


def _run_prepare(tmp_path: Path, target: Path) -> None:
    body = _function_body(opentr_text(), "fresh_prepare_owned_dir")
    bash = shutil.which("bash") or "/bin/bash"
    subprocess.run(
        [bash, "-c", f'{body}\nfresh_prepare_owned_dir "{target}" || true'],
        cwd=tmp_path,
        env={"HOME": str(tmp_path), "PATH": _path_without_docker(tmp_path)},
        capture_output=True,
        text=True,
        check=True,
    )


def test_creates_a_missing_directory_and_does_not_abort_the_caller(tmp_path: Path) -> None:
    """Ownership success depends on host privilege, so only creation is asserted."""
    target = tmp_path / "sub" / "engine"
    assert not target.exists()
    _run_prepare(tmp_path, target)
    assert target.is_dir()


def test_is_idempotent_and_keeps_existing_content(tmp_path: Path) -> None:
    """A re-up (`start dev --fresh <name>` again) must not fail or wipe the directory."""
    target = tmp_path / "engine"
    target.mkdir()
    (target / "already-here.bin").write_text("x", encoding="utf-8")
    _run_prepare(tmp_path, target)
    assert (target / "already-here.bin").exists(), "must not wipe pre-existing content"
