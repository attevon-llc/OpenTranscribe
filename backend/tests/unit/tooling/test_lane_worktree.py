"""``lane-worktree.sh`` adds, reports and removes lane worktrees in a throwaway git repository."""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
COPIED = (
    "scripts/dev/lane-worktree.sh",
    "scripts/dev/link-shared-node-modules.sh",
    "scripts/lib/model-cache-dir.sh",
    "scripts/lib/log.sh",
)


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


@pytest.fixture
def main(tmp_path: Path) -> Path:
    repo = tmp_path / "main"
    for rel in COPIED:
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO_ROOT / rel, repo / rel)
    (repo / ".gitignore").write_text(".claude/\nnode_modules\nbackend/venv\n")
    (repo / "frontend").mkdir()
    (repo / "frontend" / "package.json").write_text("{}\n")
    for shared in ("frontend/node_modules/left-pad", "docs-site/node_modules", "backend/venv"):
        (repo / shared).mkdir(parents=True)
    for tracked in ("backend/.keep", "docs-site/.keep"):
        (repo / tracked).write_text("\n")
    _git(repo, "init", "-q", "-b", "trunk")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "npx").write_text("#!/bin/bash\nexit 0\n")
    (fake / "npx").chmod(0o755)
    return repo


def _lane(repo: Path, script_dir: Path | None, *args: str) -> subprocess.CompletedProcess[str]:
    script = (script_dir or repo) / "scripts" / "dev" / "lane-worktree.sh"
    return subprocess.run(
        [str(script), *args],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PATH": f"{repo.parent / 'bin'}:{os.environ['PATH']}"},
        timeout=120,
    )


def test_add_makes_a_worktree_on_a_new_branch_with_the_shared_links(main: Path) -> None:
    result = _lane(main, None, "add", "L1", "lane/L1")
    assert result.returncode == 0, result.stderr
    wt = main / ".claude" / "worktrees" / "L1"
    assert _git(wt, "branch", "--show-current") == "lane/L1"
    assert (wt / "backend" / "venv").resolve() == (main / "backend" / "venv").resolve()
    assert (wt / "docs-site" / "node_modules").resolve() == (
        main / "docs-site" / "node_modules"
    ).resolve()
    modules = wt / "frontend" / "node_modules"
    assert modules.is_dir() and not modules.is_symlink()
    assert (modules / "left-pad").is_symlink()


def test_add_refuses_an_existing_lane_and_a_run_from_inside_a_worktree(main: Path) -> None:
    assert _lane(main, None, "add", "L1", "lane/L1").returncode == 0
    assert _lane(main, None, "add", "L1", "lane/other").returncode == 2
    inside = _lane(main, main / ".claude" / "worktrees" / "L1", "add", "L2", "lane/L2")
    assert inside.returncode == 2
    assert "not from a worktree" in inside.stderr
    assert not (main / ".claude" / "worktrees" / "L2").exists()


def test_status_lists_the_lane_with_its_dirty_count_and_stalled_filters_by_idle_time(
    main: Path,
) -> None:
    assert _lane(main, None, "add", "L1", "lane/L1").returncode == 0
    wt = main / ".claude" / "worktrees" / "L1"
    (wt / "new.txt").write_text("x\n")
    listed = _lane(main, None, "status")
    assert listed.returncode == 0, listed.stderr
    assert "L1" in listed.stdout and "dirty=1" in listed.stdout and "init" in listed.stdout
    assert _lane(main, None, "status", "--stalled", "30").stdout == ""
    for path in [*wt.rglob("*")]:
        if path.is_file() and not path.is_symlink() and "node_modules" not in path.parts:
            os.utime(path, (1_000_000_000, 1_000_000_000))
    assert _lane(main, None, "status", "--stalled", "30").stdout.startswith("STALLED L1")


def test_remove_deletes_a_merged_lane_and_its_branch(main: Path) -> None:
    assert _lane(main, None, "add", "L1", "lane/L1").returncode == 0
    result = _lane(main, None, "remove", "L1")
    assert result.returncode == 0, result.stderr
    assert not (main / ".claude" / "worktrees" / "L1").exists()
    assert "lane/L1" not in _git(main, "branch", "--list")


def test_remove_refuses_an_unmerged_branch_and_keeps_the_worktree(main: Path) -> None:
    assert _lane(main, None, "add", "L1", "lane/L1").returncode == 0
    wt = main / ".claude" / "worktrees" / "L1"
    (wt / "work.txt").write_text("work\n")
    _git(wt, "add", "work.txt")
    _git(wt, "commit", "-q", "-m", "work")
    result = _lane(main, None, "remove", "L1")
    assert result.returncode == 2
    assert "not merged" in result.stderr
    assert wt.is_dir()
    assert "lane/L1" in _git(main, "branch", "--list")


def _cache_db(path: Path, row: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE files2 (path TEXT)")
        db.execute("INSERT INTO files2 VALUES (?)", (row,))


def _rows(path: Path) -> list[str]:
    with closing(sqlite3.connect(path)) as db:
        return [r[0] for r in db.execute("SELECT path FROM files2")]


_CACHES = (".mypy_cache/3.12/cache.0.db", ".cache/ot-guards/scripts-mypy/mypy-1/3.12/cache.db")


def test_add_seeds_the_lane_with_the_main_checkouts_type_check_caches(main: Path) -> None:
    (main / ".git" / "info" / "exclude").write_text(".mypy_cache/\n.cache/\n")
    for rel in _CACHES:
        _cache_db(main / rel, rel)
    (main / ".mypy_cache" / "CACHEDIR.TAG").write_text("tag\n")
    result = _lane(main, None, "add", "L1", "lane/L1")
    assert result.returncode == 0, result.stderr
    wt = main / ".claude" / "worktrees" / "L1"
    for rel in _CACHES:
        assert _rows(wt / rel) == [rel]
    assert (wt / ".mypy_cache" / "CACHEDIR.TAG").read_text() == "tag\n"
    assert _git(wt, "status", "--porcelain", "--ignored=no") == ""


def test_add_seeds_the_lane_with_the_commit_guard_caches_that_hold_for_any_path(
    main: Path,
) -> None:
    (main / ".git" / "info" / "exclude").write_text(".cache/\n")
    guards = main / ".cache" / "ot-guards"
    guards.mkdir(parents=True)
    for name in ("markdown", "vulture", "raw-env"):
        (guards / f"{name}.json").write_text(f'{{"cache": "{name}"}}')
    assert _lane(main, None, "add", "L1", "lane/L1").returncode == 0
    seeded = main / ".claude" / "worktrees" / "L1" / ".cache" / "ot-guards"
    assert (seeded / "markdown.json").read_text() == '{"cache": "markdown"}'
    assert (seeded / "vulture.json").read_text() == '{"cache": "vulture"}'
    # The others are keyed by the worktree's absolute path: a copy would never be read.
    assert not (seeded / "raw-env.json").exists()


def test_a_cache_that_cannot_be_copied_whole_is_left_out_and_the_lane_is_still_added(
    main: Path,
) -> None:
    (main / ".git" / "info" / "exclude").write_text(".mypy_cache*\n.cache/\n")
    (main / ".mypy_cache" / "3.12").mkdir(parents=True)
    (main / ".mypy_cache" / "3.12" / "cache.0.db").write_bytes(b"not a database" * 100)
    result = _lane(main, None, "add", "L1", "lane/L1")
    assert result.returncode == 0, result.stderr
    assert "starts cold" in result.stderr
    wt = main / ".claude" / "worktrees" / "L1"
    assert not list(wt.glob(".mypy_cache*"))


def test_add_refreshes_the_new_worktrees_index(main: Path) -> None:
    # A fresh worktree's index is "racily clean": every `git diff` re-hashes the tree until
    # something writes the refreshed index back. pre-commit runs two diffs per hook.
    log = main.parent / "git.log"
    real = shutil.which("git")
    assert real is not None
    shim = main.parent / "bin" / "git"
    shim.write_text(f'#!/bin/bash\necho "$*" >>"{log}"\nexec "{real}" "$@"\n')
    shim.chmod(0o755)
    assert _lane(main, None, "add", "L1", "lane/L1").returncode == 0
    calls = log.read_text().splitlines()
    added = next(i for i, c in enumerate(calls) if " worktree add " in c)
    wt = main / ".claude" / "worktrees" / "L1"
    assert f"-C {wt} update-index -q --refresh" in calls[added + 1 :]
