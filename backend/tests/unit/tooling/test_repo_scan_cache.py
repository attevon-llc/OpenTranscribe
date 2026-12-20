"""The scan cache never serves an answer for a tree it was not computed from.

``tests.fixtures.repo_scan.cached_scan`` shares one repository scan between tests, xdist workers
and runs. Its whole value rests on one promise: any change to a tracked or unignored file changes
the key. Each case below builds a throwaway git tree, caches a scan of it, changes the tree one
way, and requires the scan to run again with the new answer. A control proves the cache does
hit on an unchanged tree, so "always recompute" cannot satisfy the invalidation cases.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from tests.fixtures.repo_scan import cached_scan
from tests.fixtures.repo_scan import tree_fingerprint

pytestmark = pytest.mark.unit

BACKEND = Path(__file__).resolve().parents[3]


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(root), *args],
        check=True,
        capture_output=True,
    )


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    (root / "a.py").write_text("x = 1\n")
    (root / "b.py").write_text("y = 2\n")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "init")
    return root


class _Scan:
    """A scan that counts its runs and answers with the total size of the tree's files."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.runs = 0

    def __call__(self) -> int:
        self.runs += 1
        return sum(p.stat().st_size for p in self.root.glob("*.py"))


def _cached(tree: Path, cache: Path, scan: _Scan) -> int:
    answer: int = cached_scan("test.size", scan, root=tree, cache_dir=cache)
    return answer


def test_an_unchanged_tree_is_scanned_once_and_the_answer_is_shared(tree: Path, tmp_path: Path):
    cache = tmp_path / "cache"
    scan = _Scan(tree)
    first = _cached(tree, cache, scan)
    assert _cached(tree, cache, scan) == first
    assert scan.runs == 1
    # A fresh process has no in-process memo: the disk entry must answer, with no second scan.
    code = textwrap.dedent(
        f"""
        from pathlib import Path
        from tests.fixtures.repo_scan import cached_scan
        def boom():
            raise SystemExit("the scan ran again")
        print(cached_scan("test.size", boom, root=Path({str(tree)!r}), cache_dir=Path({str(cache)!r})))
        """
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        cwd=BACKEND,
        env={"PYTHONPATH": str(BACKEND), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == str(first)


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(lambda r: (r / "a.py").write_text("x = 100000\n"), id="unstaged-edit"),
        pytest.param(lambda r: (r / "new.py").write_text("z = 3\n"), id="untracked-file"),
        pytest.param(lambda r: (r / "b.py").unlink(), id="deleted-file"),
    ],
)
def test_a_changed_tree_is_scanned_again_and_the_answer_changes(tree: Path, tmp_path: Path, change):
    cache = tmp_path / "cache"
    scan = _Scan(tree)
    before = _cached(tree, cache, scan)
    before_key = tree_fingerprint(tree)
    change(tree)
    assert tree_fingerprint(tree) != before_key
    after = _cached(tree, cache, scan)
    assert scan.runs == 2
    assert after != before


def test_a_committed_change_is_scanned_again(tree: Path, tmp_path: Path):
    cache = tmp_path / "cache"
    scan = _Scan(tree)
    before = _cached(tree, cache, scan)
    (tree / "a.py").write_text("x = 100000\n")
    _git(tree, "commit", "-q", "-am", "edit")
    after = _cached(tree, cache, scan)
    assert (scan.runs, after != before) == (2, True)


def test_the_same_edit_reverted_returns_to_the_first_answer_without_a_third_scan(
    tree: Path, tmp_path: Path
):
    cache = tmp_path / "cache"
    scan = _Scan(tree)
    original = _cached(tree, cache, scan)
    (tree / "a.py").write_text("x = 100000\n")
    assert _cached(tree, cache, scan) != original
    (tree / "a.py").write_text("x = 1\n")
    assert _cached(tree, cache, scan) == original
    assert scan.runs == 2


def test_two_scans_with_different_names_do_not_share_an_answer(tree: Path, tmp_path: Path):
    cache = tmp_path / "cache"
    one = cached_scan("test.one", lambda: 1, root=tree, cache_dir=cache)
    two = cached_scan("test.two", lambda: 2, root=tree, cache_dir=cache)
    assert (one, two) == (1, 2)


def test_a_tree_that_is_not_a_git_checkout_is_never_cached(tmp_path: Path):
    plain = tmp_path / "plain"
    plain.mkdir()
    assert tree_fingerprint(plain) is None
    runs: list[int] = []

    def scan() -> int:
        runs.append(1)
        return len(runs)

    first = cached_scan("test.plain", scan, root=plain)
    second = cached_scan("test.plain", scan, root=plain)
    assert (first, second, len(runs)) == (1, 2, 2)
