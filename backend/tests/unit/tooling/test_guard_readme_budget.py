"""Tests for ``scripts/guards/check_readme_budget.py``, each on a throwaway git tree."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
_SCRIPT = _REPO / "scripts" / "guards" / "check_readme_budget.py"
_REASON = "fixture reason: the guard is proven on a temp tree"


def _lines(n: int) -> str:
    return "".join(f"line {i}\n" for i in range(n))


def _tree(root: Path, files: dict[str, str]) -> Path:
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True, capture_output=True)
    files = {"scripts/guards/_baseline.py": "", **files}
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True, capture_output=True)
    return root


def _run(root: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(_SCRIPT), "--root", str(root), *extra],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.unit
def test_root_readme_at_80_passes_and_an_81st_line_fails(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"README.md": _lines(80)})
    assert _run(root, "--empty").returncode == 0
    (root / "README.md").write_text(_lines(81), encoding="utf-8")
    result = _run(root, "--empty")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "README.md: 81 lines" in result.stderr


@pytest.mark.unit
def test_other_readme_budget_is_60(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"backend/README.md": _lines(61), "docs/design/README.md": _lines(900)})
    result = _run(root, "--empty")
    assert result.returncode == 1
    assert "backend/README.md: 61 lines" in result.stderr
    assert "docs/design" not in result.stderr


@pytest.mark.unit
def test_generated_block_is_not_counted(tmp_path: Path) -> None:
    text = "<!-- BEGIN GENERATED -->\n" + _lines(500) + "<!-- END GENERATED -->\n" + _lines(10)
    crate = "<!-- BEGIN CRATE MAP -->\n" + _lines(500) + "<!-- END CRATE MAP -->\n"
    root = _tree(tmp_path, {"scripts/README.md": text, "engine/README.md": crate})
    assert _run(root, "--empty").returncode == 0


@pytest.mark.unit
def test_missing_end_marker_fails(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"scripts/README.md": "<!-- BEGIN GENERATED -->\nx\n"})
    result = _run(root, "--empty")
    assert result.returncode == 1
    assert "missing <!-- END GENERATED -->" in result.stderr


@pytest.mark.unit
def test_baseline_allows_old_debt_but_not_growth_and_tighten_lowers(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"backend/README.md": _lines(70)})
    assert _run(root, "--write-baseline", "--reason", _REASON).returncode == 0
    assert _run(root).returncode == 0
    (root / "backend/README.md").write_text(_lines(71), encoding="utf-8")
    assert "grew past" in _run(root).stderr
    (root / "backend/README.md").write_text(_lines(65), encoding="utf-8")
    assert "tightened 1" in _run(root, "--tighten").stderr
    assert _run(root).returncode == 0
    (root / "backend/README.md").write_text(_lines(10), encoding="utf-8")
    assert _run(root, "--tighten").returncode == 0
    assert _run(root).returncode == 0
