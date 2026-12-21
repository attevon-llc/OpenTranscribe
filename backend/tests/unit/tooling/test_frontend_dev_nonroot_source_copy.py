"""The non-root dev frontend proof copies the source as git sees it, never generated output.

``scripts/test/test-frontend-dev-nonroot.sh`` copies ``frontend/`` into a scratch tree to mount as
``/app``. It used to tar the whole folder minus ``node_modules`` and ``.svelte-kit``, so it also read
``coverage/``: in the release pipeline another leg writes vitest coverage into the same checkout,
and the leg failed with ``tar: ./coverage/.tmp: file changed as we read it``.

The real script runs here against a throwaway git tree, with a stand-in ``docker`` on PATH that
lists the scratch copy at the first ``docker run`` and stops the script there.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPT = REPO_ROOT / "scripts" / "test" / "test-frontend-dev-nonroot.sh"

_DOCKER_STUB = """#!/usr/bin/env bash
case "$1" in
    run)
        for d in "$TMPDIR"/ot-fn-proof.*; do (cd "$d" && find . -type f | sort) >"$SNAPSHOT"; done
        exit 1 ;;
    *) exit 0 ;;
esac
"""


def _write(path: Path, text: str = "x\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, timeout=60)


@pytest.fixture
def copied(tmp_path: Path) -> list[str]:
    """The files the script copied into its scratch tree, relative to ``frontend/``."""
    repo = tmp_path / "repo"
    script = repo / "scripts" / "test" / SCRIPT.name
    script.parent.mkdir(parents=True)
    shutil.copy2(SCRIPT, script)
    front = repo / "frontend"
    _write(repo / ".gitignore", "coverage/\nnode_modules/\n.svelte-kit/\nbuild/\n")
    for tracked in ("package.json", "src/app.ts", "src/gone.ts"):
        _write(front / tracked)
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    (front / "src" / "gone.ts").unlink()  # tracked, deleted in the work tree: not an error
    _write(front / "src" / "new.ts")  # untracked, not ignored: part of the source
    for generated in (
        "coverage/.tmp/coverage-0.json",
        "build/index.js",
        "node_modules/vite/index.js",
        ".svelte-kit/generated/root.js",
    ):
        _write(front / generated)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write(bin_dir / "docker", _DOCKER_STUB)
    (bin_dir / "docker").chmod(0o755)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    snapshot = tmp_path / "snapshot.txt"
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "TMPDIR": str(scratch),
        "SNAPSHOT": str(snapshot),
    }
    done = subprocess.run(
        ["bash", str(script)], env=env, capture_output=True, text=True, timeout=120, check=False
    )
    assert snapshot.is_file(), f"the script never reached docker run:\n{done.stderr}"
    return [line.removeprefix("./") for line in snapshot.read_text().split()]


def test_the_copy_is_the_source_git_sees(copied: list[str]) -> None:
    assert copied == ["package.json", "src/app.ts", "src/new.ts"]


def test_generated_output_is_never_read(copied: list[str]) -> None:
    for generated in ("coverage/", "build/", "node_modules/", ".svelte-kit/"):
        assert not any(path.startswith(generated) for path in copied), (generated, copied)
