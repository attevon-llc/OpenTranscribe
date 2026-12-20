"""Tests for ``scripts/guards/check_parity_ledger.py``, each on a throwaway git tree."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
_SCRIPT = _REPO / "scripts" / "guards" / "check_parity_ledger.py"
_LEDGER = "backend/tests/parity/ledger/be-7.tsv"
_TWO_TESTS = (
    "def test_keep():\n    assert 1\n\n\nclass TestA:\n    def test_gone(self):\n        assert 1\n"
)
_ONE_TEST = "def test_keep():\n    assert 1\n"
_TEST_FILE = "backend/tests/unit/test_sample.py"


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        check=True,
        capture_output=True,
    )


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q")
    _write(tmp_path, _TEST_FILE, _TWO_TESTS)
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "base")
    return tmp_path


def _run(root: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(_SCRIPT), "--root", str(root), *extra],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.unit
def test_deleted_test_without_a_row_fails(tree: Path) -> None:
    _write(tree, _TEST_FILE, _ONE_TEST)
    _git(tree, "add", "-A")
    result = _run(tree)
    assert result.returncode == 1, result.stderr
    assert f"{_TEST_FILE}::TestA.test_gone" in result.stderr


@pytest.mark.unit
def test_a_changed_binary_file_under_tests_is_not_read_as_text(tree: Path) -> None:
    image = "backend/tests/e2e/__screenshots__/home.png"
    path = tree / image
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n\x00one")
    _git(tree, "add", "-A")
    _git(tree, "commit", "-q", "-m", "image")
    path.write_bytes(b"\x89PNG\r\n\x1a\n\x00two")
    _git(tree, "add", "-A")
    result = _run(tree)
    assert result.returncode == 0, result.stderr


@pytest.mark.unit
def test_deleted_test_with_a_row_passes(tree: Path) -> None:
    _write(tree, _TEST_FILE, _ONE_TEST)
    _write(tree, _LEDGER, f"{_TEST_FILE}::TestA.test_gone\tmoved to test_new.py::test_gone\n")
    _git(tree, "add", "-A")
    result = _run(tree)
    assert result.returncode == 0, result.stderr


@pytest.mark.unit
def test_phase_exit_mode_compares_two_commits(tree: Path) -> None:
    _write(tree, _TEST_FILE, _ONE_TEST)
    _git(tree, "commit", "-q", "-am", "delete")
    assert _run(tree, "--base", "HEAD~1", "--head", "HEAD").returncode == 1
    _write(tree, _LEDGER, f"{_TEST_FILE}::TestA.test_gone\tsuperseded\n")
    _git(tree, "add", "-A")
    _git(tree, "commit", "-q", "-m", "row")
    assert _run(tree, "--base", "HEAD~2", "--head", "HEAD").returncode == 0


@pytest.mark.unit
def test_a_row_without_a_reason_fails(tree: Path) -> None:
    _write(tree, _TEST_FILE, _ONE_TEST)
    _write(tree, _LEDGER, f"{_TEST_FILE}::TestA.test_gone\n")
    _git(tree, "add", "-A")
    result = _run(tree)
    assert result.returncode == 1, result.stderr
    assert "expected" in result.stderr


@pytest.mark.unit
def test_no_test_file_changed_passes(tree: Path) -> None:
    _write(tree, "README.md", "x\n")
    _git(tree, "add", "-A")
    assert _run(tree).returncode == 0


@pytest.mark.unit
def test_unparseable_python_fails_closed(tree: Path) -> None:
    _write(tree, _TEST_FILE, "def test_x(:\n")
    _git(tree, "add", "-A")
    result = _run(tree)
    assert result.returncode == 1, result.stderr
    assert "does not parse" in result.stderr


@pytest.mark.unit
def test_unreadable_input_exits_two(tmp_path: Path) -> None:
    result = _run(tmp_path, "--base", "no-such-ref")
    assert result.returncode == 2, result.stderr


def _branch_off_and_delete(tree: Path) -> str:
    """Fork ``pr``, delete a test there, and let the target branch move on with an unrelated test."""
    target = subprocess.run(
        ["git", "-C", str(tree), "rev-parse", "--abbrev-ref", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    _git(tree, "checkout", "-q", "-b", "pr")
    _write(tree, _TEST_FILE, _ONE_TEST)
    _git(tree, "commit", "-q", "-am", "delete a test")
    _git(tree, "checkout", "-q", target)
    _write(tree, "backend/tests/unit/test_other.py", "def test_other():\n    assert 1\n")
    _git(tree, "add", "-A")
    _git(tree, "commit", "-q", "-m", "target moves on")
    _git(tree, "checkout", "-q", "pr")
    return target


@pytest.mark.unit
def test_merge_base_mode_fails_a_pr_that_deleted_a_test(tree: Path) -> None:
    """The CI mode: no staged change, the PR branch is compared with where it left the target."""
    target = _branch_off_and_delete(tree)
    assert _run(tree).returncode == 0, "the commit-stage mode sees an empty index and passes"
    result = _run(tree, "--merge-base", "--base", target, "--head", "HEAD")
    assert result.returncode == 1, result.stderr
    assert f"{_TEST_FILE}::TestA.test_gone" in result.stderr


@pytest.mark.unit
def test_merge_base_mode_ignores_tests_the_target_gained_meanwhile(tree: Path) -> None:
    """A plain two-tip diff would call the target's new test file a deletion; merge-base must not."""
    target = _branch_off_and_delete(tree)
    _write(tree, _LEDGER, f"{_TEST_FILE}::TestA.test_gone\tsuperseded\n")
    _git(tree, "add", "-A")
    _git(tree, "commit", "-q", "-m", "row")
    result = _run(tree, "--merge-base", "--base", target, "--head", "HEAD")
    assert result.returncode == 0, result.stderr
