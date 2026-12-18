"""Behavioural tests for ``scripts/guards/check_docstring_ratchet.py``.

Each case builds a throwaway tree and runs the real guard (and so the real, pinned ruff) against
it, so a guard that scans nothing, or that lets a ``noqa`` hide a missing docstring, fails here.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

_GUARD_PATH = (
    Path(__file__).resolve().parents[4] / "scripts" / "guards" / "check_docstring_ratchet.py"
)
REASON = "docstrings written before the rules were enforced"


def _load_guard() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_docstring_ratchet_under_test", _GUARD_PATH)
    assert spec is not None and spec.loader is not None, f"cannot load {_GUARD_PATH}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


guard = _load_guard()

DOCUMENTED = 'def f():\n    """Return one."""\n    return 1\n'
UNDOCUMENTED = "def f():\n    return 1\n"
NOQA_HIDDEN = "def f():  # noqa: D103\n    return 1\n"


def _tree(tmp_path: Path, files: dict[str, str]) -> Path:
    for target in guard.ruff_guard.TARGETS:
        (tmp_path / target).mkdir(parents=True, exist_ok=True)
    for rel, body in files.items():
        (tmp_path / rel).write_text(body, encoding="utf-8")
    return tmp_path


def _run(root: Path, *extra: str) -> int:
    code: int = guard.main(["--root", str(root), "--baseline", str(root / "ds.txt"), *extra])
    return code


def test_documented_tree_passes(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"backend/app/ok.py": '"""Module."""\n\n' + DOCUMENTED})
    assert _run(root) == 0


def test_a_new_undocumented_function_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _tree(tmp_path, {"backend/app/bad.py": '"""Module."""\n\n' + UNDOCUMENTED})
    assert _run(root) == 1
    assert "backend/app/bad.py::D103" in capsys.readouterr().err


def test_noqa_does_not_hide_a_missing_docstring(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"backend/app/bad.py": '"""Module."""\n\n' + NOQA_HIDDEN})
    assert _run(root) == 1


def test_baselined_finding_passes_but_a_second_one_fails(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"backend/app/bad.py": '"""Module."""\n\n' + UNDOCUMENTED})
    assert _run(root, "--write-baseline", "--reason", REASON) == 0
    assert _run(root) == 0
    (root / "backend/app/bad.py").write_text(
        '"""Module."""\n\n' + UNDOCUMENTED + "\n\ndef g():\n    return 2\n", encoding="utf-8"
    )
    assert _run(root) == 1


def test_fixing_the_docstring_leaves_a_stale_entry_that_tighten_removes(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"backend/app/bad.py": '"""Module."""\n\n' + UNDOCUMENTED})
    assert _run(root, "--write-baseline", "--reason", REASON) == 0
    (root / "backend/app/bad.py").write_text('"""Module."""\n\n' + DOCUMENTED, encoding="utf-8")
    assert _run(root) == 1
    assert _run(root, "--tighten") == 0
    assert (root / "ds.txt").read_text(encoding="utf-8").strip() == ""


def test_missing_target_directory_is_an_error_not_a_pass(tmp_path: Path) -> None:
    assert _run(tmp_path) == 2


def test_empty_reports_the_baselined_finding_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _tree(tmp_path, {"backend/app/bad.py": '"""Module."""\n\n' + UNDOCUMENTED})
    assert _run(root, "--write-baseline", "--reason", REASON) == 0
    before = (root / "ds.txt").read_text(encoding="utf-8")
    assert _run(root) == 0
    capsys.readouterr()
    assert _run(root, "--empty") == 1
    assert "backend/app/bad.py::D103" in capsys.readouterr().err
    assert (root / "ds.txt").read_text(encoding="utf-8") == before
