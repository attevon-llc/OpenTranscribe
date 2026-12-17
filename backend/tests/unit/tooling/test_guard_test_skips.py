"""Tests for ``scripts/guards/check_test_skips.py``, each on a throwaway git tree."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
_SCRIPT = _REPO / "scripts" / "guards" / "check_test_skips.py"
# Built from pieces so this file carries no skip site of its own.
_PY_SKIP = "def test_a():\n    pytest." + "skip('no')\n"
_RS_SKIP = "#[" + "ignore]\n#[test]\nfn t() {}\n"
_TS_SKIP = "it." + "skip('x', () => {});\n"
_CLEAN = "def test_a():\n    assert 1\n"
_REASON = "fixture reason: the guard is proven on a temp tree"


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def _tree(root: Path, files: dict[str, str]) -> Path:
    _git(root, "init", "-q")
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (root / "scripts/guards").mkdir(parents=True, exist_ok=True)
    (root / "scripts/guards/_baseline.py").write_text("", encoding="utf-8")
    _git(root, "add", "-A")
    return root


def _run(root: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(_SCRIPT), "--root", str(root), *extra],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("rel", "text"),
    [
        ("backend/tests/test_a.py", _PY_SKIP),
        ("backend/tests/test_a.py", "@pytest.mark." + "xfail\ndef test_a():\n    assert 1\n"),
        ("backend/tests/test_a.py", "x = pytest." + "importorskip('y')\n"),
        ("engine/crates/c/tests/t.rs", _RS_SKIP),
        ("frontend/src/a.test.ts", _TS_SKIP),
        ("frontend/src/a.test.ts", "it." + "todo('later');\n"),
    ],
)
def test_a_new_skip_site_fails_against_an_empty_baseline(
    tmp_path: Path, rel: str, text: str
) -> None:
    root = _tree(tmp_path, {rel: text})
    result = _run(root)
    assert result.returncode == 1, result.stdout + result.stderr
    assert rel in result.stderr
    assert "new violation" in result.stderr


@pytest.mark.unit
def test_a_clean_tree_passes(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"backend/tests/test_a.py": _CLEAN})
    assert _run(root).returncode == 0


@pytest.mark.unit
def test_a_recorded_skip_passes_and_a_second_one_fails(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"backend/tests/test_a.py": _PY_SKIP})
    assert _run(root, "--write-baseline", "--reason", _REASON).returncode == 0
    assert _run(root).returncode == 0
    (root / "backend/tests/test_a.py").write_text(_PY_SKIP + _PY_SKIP, encoding="utf-8")
    result = _run(root)
    assert result.returncode == 1
    assert "grew past the baseline" in result.stderr


@pytest.mark.unit
def test_empty_ignores_the_baseline(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"backend/tests/test_a.py": _PY_SKIP})
    assert _run(root, "--write-baseline", "--reason", _REASON).returncode == 0
    assert _run(root, "--empty").returncode == 1


@pytest.mark.unit
def test_a_removed_skip_must_lower_the_baseline(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"backend/tests/test_a.py": _PY_SKIP})
    assert _run(root, "--write-baseline", "--reason", _REASON).returncode == 0
    (root / "backend/tests/test_a.py").write_text(_CLEAN, encoding="utf-8")
    result = _run(root, "--tighten")
    assert result.returncode == 0, result.stderr
    assert _run(root).returncode == 0


@pytest.mark.unit
def test_not_a_git_tree_exits_two(tmp_path: Path) -> None:
    (tmp_path / "scripts/guards").mkdir(parents=True)
    (tmp_path / "scripts/guards/_baseline.py").write_text("", encoding="utf-8")
    result = _run(tmp_path)
    assert result.returncode == 2, result.stderr
