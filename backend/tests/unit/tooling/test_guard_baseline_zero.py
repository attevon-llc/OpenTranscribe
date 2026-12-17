"""Tests for ``scripts/guards/check_baseline_zero.py``: a baseline that reached zero stays there."""

from __future__ import annotations

from pathlib import Path

import pytest
from _guard_harness import load_guard

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[4]
guard = load_guard("check_baseline_zero.py")


def _tree(tmp_path: Path, zero: str, baselines: dict[str, str]) -> Path:
    folder = tmp_path / "scripts" / "guards" / "baselines"
    folder.mkdir(parents=True)
    (folder / "ZERO").write_text(zero, encoding="utf-8")
    for name, text in baselines.items():
        (folder / name).write_text(text, encoding="utf-8")
    return tmp_path


def _run(root: Path, capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    code = guard.main(["--root", str(root)])
    out = capsys.readouterr()
    return int(code), out.out + out.err


def test_empty_listed_baselines_pass(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _tree(tmp_path, "# reached zero\na.txt\nb.txt\n", {"a.txt": "", "b.txt": "# note\n\n"})
    code, out = _run(root, capsys)
    assert code == 0, out
    assert "2 baseline(s) at zero" in out


def test_an_entry_in_a_listed_baseline_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _tree(tmp_path, "a.txt\n", {"a.txt": "backend/app/x.py\t1\tplanted\n"})
    code, out = _run(root, capsys)
    assert code == 1
    assert "scripts/guards/baselines/a.txt: 1 entry (line 1)" in out


def test_an_unknown_name_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _tree(tmp_path, "a.txt\nmissing.txt\n", {"a.txt": ""})
    code, out = _run(root, capsys)
    assert code == 1
    assert "ZERO: missing.txt: no such baseline" in out


@pytest.mark.parametrize(
    ("name", "problem"),
    [
        ("size_stats.json", "not a baseline file"),
        ("ZERO", "not a baseline file"),
        ("../a.txt", "not a baseline file"),
    ],
)
def test_a_name_that_is_not_a_baseline_file_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str, problem: str
) -> None:
    root = _tree(tmp_path, f"{name}\n", {"size_stats.json": "{}\n"})
    code, out = _run(root, capsys)
    assert code == 1
    assert problem in out


def test_a_name_listed_twice_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _tree(tmp_path, "a.txt\na.txt\n", {"a.txt": ""})
    code, out = _run(root, capsys)
    assert code == 1
    assert "listed twice" in out


def test_no_zero_list_is_unusable_input(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "scripts" / "guards" / "baselines").mkdir(parents=True)
    code, out = _run(tmp_path, capsys)
    assert code == 2
    assert "ZERO is missing" in out


def test_the_real_tree_passes(capsys: pytest.CaptureFixture[str]) -> None:
    code, out = _run(_REPO, capsys)
    assert code == 0, out


def test_the_real_list_holds_the_baselines_that_reached_zero() -> None:
    zero = (_REPO / "scripts" / "guards" / "baselines" / "ZERO").read_text(encoding="utf-8")
    listed = set(guard.listed_names(zero))
    assert {
        "api_boundary.txt",
        "buf_lint.txt",
        "hidden_mypy.txt",
        "knip.txt",
        "madge_cycles.txt",
        "migration_safety.txt",
        "process_ids.txt",
        "raw_env.txt",
        "stylelint.txt",
        "suppressions.txt",
        "svelte_unused.txt",
        "type_ignore.txt",
        "vulture.txt",
    } <= listed
