"""Tests for ``scripts/guards/check_tier_matrix.py``, each on a throwaway git tree."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
_SCRIPT = _REPO / "scripts" / "guards" / "check_tier_matrix.py"
_ROOT_TOML = '[tool.pytest.ini_options]\nmarkers = ["unit: fast"]\n'
_BACKEND_TOML = '[tool.pytest.ini_options]\nmarkers = ["gpu: needs a card"]\n'
_E2E_INI = "[pytest]\nmarkers =\n    smoke: smoke run\n"
_TIERS = """
[tier.unit]
description = "fast"
runs = "leg 1.2"
needs = []
paths = ["backend/tests/unit/**"]
markers = ["unit"]

[tier.gpu]
description = "device"
runs = "leg 2b"
needs = ["gpu"]
paths = ["backend/tests/gpu/**"]
markers = ["gpu"]

[tier.e2e]
description = "browser"
runs = "leg 2a"
needs = ["stack"]
paths = ["backend/tests/e2e/**"]
markers = ["smoke"]
"""
_FILES = {
    "pyproject.toml": _ROOT_TOML,
    "backend/pyproject.toml": _BACKEND_TOML,
    "backend/tests/e2e/pytest.ini": _E2E_INI,
    "backend/tests/unit/test_a.py": "def test_a():\n    assert 1\n",
    "backend/tests/gpu/test_g.py": "def test_g():\n    assert 1\n",
    "backend/tests/e2e/test_e.py": "def test_e():\n    assert 1\n",
    "scripts/guards/tiers.toml": _TIERS,
    "scripts/guards/_baseline.py": "",
}


def _tree(root: Path, **overrides: str | None) -> Path:
    files = {**_FILES, **overrides}
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True, capture_output=True)
    for rel, text in files.items():
        if text is None:
            continue
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True, capture_output=True)
    return root


def _run(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(_SCRIPT), "--root", str(root)],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.unit
def test_a_covered_tree_passes(tmp_path: Path) -> None:
    result = _run(_tree(tmp_path))
    assert result.returncode == 0, result.stderr


@pytest.mark.unit
def test_a_marker_only_in_the_e2e_ini_needs_a_tier(tmp_path: Path) -> None:
    root = _tree(tmp_path, **{"backend/tests/e2e/pytest.ini": _E2E_INI + "    orphan: no tier\n"})
    result = _run(root)
    assert result.returncode == 1
    assert "marker 'orphan' is registered but no tier names it" in result.stderr


@pytest.mark.unit
def test_a_tier_marker_registered_nowhere_fails(tmp_path: Path) -> None:
    root = _tree(
        tmp_path, **{"scripts/guards/tiers.toml": _TIERS.replace('["smoke"]', '["smoke", "ghost"]')}
    )
    result = _run(root)
    assert result.returncode == 1
    assert "tier marker 'ghost'" in result.stderr


@pytest.mark.unit
def test_a_tier_path_that_matches_nothing_fails(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        **{"scripts/guards/tiers.toml": _TIERS.replace('"backend/tests/e2e/**"', '"nowhere/**"')},
    )
    result = _run(root)
    assert result.returncode == 1
    assert "matches no tracked file" in result.stderr
    assert "backend/tests/e2e/test_e.py: test file belongs to no tier" in result.stderr


@pytest.mark.unit
def test_a_test_file_in_no_tier_fails(tmp_path: Path) -> None:
    root = _tree(tmp_path, **{"backend/tests/loose/test_x.py": "def test_x():\n    assert 1\n"})
    result = _run(root)
    assert result.returncode == 1
    assert "backend/tests/loose/test_x.py: test file belongs to no tier" in result.stderr


@pytest.mark.unit
def test_the_gpu_tier_must_name_a_leg(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        **{"scripts/guards/tiers.toml": _TIERS.replace('runs = "leg 2b"', 'runs = "nothing"')},
    )
    result = _run(root)
    assert result.returncode == 1
    assert "must name the leg" in result.stderr


@pytest.mark.unit
def test_unreadable_input_exits_two(tmp_path: Path) -> None:
    result = _run(_tree(tmp_path, **{"scripts/guards/tiers.toml": "[tier.unit\n"}))
    assert result.returncode == 2, result.stderr


def _junit(path: Path, cases: dict[str, bool]) -> None:
    """Write a junit file; ``cases`` maps ``classname::name`` to whether it was skipped."""
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = ""
    for case, skipped in cases.items():
        classname, name = case.split("::")
        body = '<skipped message="no card"/>' if skipped else ""
        rows += f'<testcase classname="{classname}" name="{name}">{body}</testcase>'
    path.write_text(f"<testsuites><testsuite>{rows}</testsuite></testsuites>", encoding="utf-8")


def _run_junit(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(_SCRIPT), "--junit", *args],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.unit
def test_junit_reports_only_ids_skipped_in_every_leg(tmp_path: Path) -> None:
    prep, rnd = tmp_path / "prep", tmp_path / "round"
    _junit(prep / "a.xml", {"t.m::test_never": True, "t.m::test_leg": True, "t.m::test_ok": False})
    _junit(rnd / "b.xml", {"t.m::test_never": True, "t.m::test_leg": False, "t.m::test_ok": True})
    result = _run_junit(str(prep), str(rnd))
    assert result.returncode == 1
    assert result.stdout.split() == ["t.m::test_never"]
    allow = tmp_path / "round-only.txt"
    allow.write_text("t.m::test_never\n", encoding="utf-8")
    clean = _run_junit(str(prep), str(rnd), "--round-only", str(allow))
    assert clean.returncode == 0, clean.stdout
    assert clean.stdout.strip() == ""
