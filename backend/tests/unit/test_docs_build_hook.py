"""``scripts/build/docs-build.sh`` never installs dependencies inside a linked git worktree.

Owner rule: every worktree shares the main checkout's dependencies. The docs-build pre-push hook
used to run ``npm ci`` whenever ``docs-site/node_modules`` was missing, which put a 1400-package
install into each worktree that pushed. The script links the shared ``node_modules`` instead, or
skips with a message; only the main checkout and CI install. Each case runs the real script and
real ``git worktree`` against a stub ``npm`` that records its arguments.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]


def _git(cwd: Path, *args: str) -> None:
    subprocess.run([*GIT, *args], cwd=cwd, check=True, capture_output=True, timeout=60)


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """A main checkout holding the two scripts and a docs-site, plus a stub ``npm`` on PATH."""
    main = tmp_path / "main"
    (main / "scripts" / "dev").mkdir(parents=True)
    (main / "scripts" / "build").mkdir()
    (main / "docs-site").mkdir()
    (main / "docs-site" / "package.json").write_text("{}\n")
    for name in ("build/docs-build.sh", "dev/link-shared-node-modules.sh"):
        shutil.copy(SCRIPTS / name, main / "scripts" / name)
    _git(main, "init", "-q", "-b", "main")
    _git(main, "add", ".")
    _git(main, "commit", "-q", "-m", "init")
    stub = tmp_path / "bin"
    stub.mkdir()
    (stub / "npm").write_text(f'#!/bin/sh\necho "$@" >> "{tmp_path}/npm.log"\n')
    (stub / "npm").chmod(0o755)
    return main


def _run(repo: Path, tmp_path: Path, **env: str) -> subprocess.CompletedProcess[str]:
    path = f"{tmp_path / 'bin'}:{os.environ['PATH']}"
    return subprocess.run(
        [str(repo / "scripts" / "build" / "docs-build.sh")],
        cwd=repo,
        env={**os.environ, "PATH": path, **env},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _npm_calls(tmp_path: Path) -> list[str]:
    log = tmp_path / "npm.log"
    return log.read_text().splitlines() if log.exists() else []


def _worktree(main: Path, tmp_path: Path) -> Path:
    worktree = tmp_path / "wt"
    _git(main, "worktree", "add", "-q", str(worktree), "-b", "lane")
    return worktree


def test_a_linked_worktree_links_the_shared_modules_and_never_installs(
    checkout: Path, tmp_path: Path
) -> None:
    (checkout / "docs-site" / "node_modules" / "left-pad").mkdir(parents=True)
    worktree = _worktree(checkout, tmp_path)

    result = _run(worktree, tmp_path)

    assert result.returncode == 0, result.stderr
    assert _npm_calls(tmp_path) == ["run build"]
    linked = worktree / "docs-site" / "node_modules" / "left-pad"
    assert linked.is_symlink()
    assert linked.resolve() == (checkout / "docs-site" / "node_modules" / "left-pad").resolve()


def test_a_linked_worktree_without_shared_modules_skips_with_a_message(
    checkout: Path, tmp_path: Path
) -> None:
    worktree = _worktree(checkout, tmp_path)

    result = _run(worktree, tmp_path)

    assert result.returncode == 0, result.stderr
    assert "skipped" in result.stderr
    assert "OT_SHARED_DOCS_NODE_MODULES" in result.stderr
    assert _npm_calls(tmp_path) == []
    assert not (worktree / "docs-site" / "node_modules").exists()


def test_the_override_names_the_shared_modules_of_another_checkout(
    checkout: Path, tmp_path: Path
) -> None:
    shared = tmp_path / "elsewhere" / "node_modules"
    (shared / "left-pad").mkdir(parents=True)
    worktree = _worktree(checkout, tmp_path)

    result = _run(worktree, tmp_path, OT_SHARED_DOCS_NODE_MODULES=str(shared))

    assert result.returncode == 0, result.stderr
    assert _npm_calls(tmp_path) == ["run build"]
    assert (worktree / "docs-site" / "node_modules" / "left-pad").is_symlink()


def test_the_main_checkout_installs_when_nothing_is_there(checkout: Path, tmp_path: Path) -> None:
    """CI never installs docs-site, so the hook's fallback is what keeps the build covered."""
    result = _run(checkout, tmp_path)

    assert result.returncode == 0, result.stderr
    assert _npm_calls(tmp_path) == ["ci --ignore-scripts", "run build"]


def test_installed_modules_are_used_as_they_are(checkout: Path, tmp_path: Path) -> None:
    (checkout / "docs-site" / "node_modules").mkdir()

    result = _run(checkout, tmp_path)

    assert result.returncode == 0, result.stderr
    assert _npm_calls(tmp_path) == ["run build"]
