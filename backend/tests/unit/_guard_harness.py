"""Shared scaffolding for the tests of ``scripts/guards/check_*.py`` ratchet guards."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

REPO = Path(__file__).resolve().parents[3]


def load_guard(script: str) -> ModuleType:
    """Import ``scripts/guards/<script>.py`` as a fresh module named ``<script>_under_test``."""
    path = REPO / "scripts" / "guards" / f"{script}.py"
    sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location(f"{script}_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def make_tree(tmp_path: Path, files: dict[str, str]) -> Path:
    """Write ``files`` (relative path -> text) under ``tmp_path`` and return it."""
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path


def run_guard(guard: ModuleType, root: Path, baseline: Path, *extra: str) -> int:
    """Run ``guard.main`` against ``root`` with ``baseline`` and return its exit code."""
    code: int = guard.main(["--root", str(root), "--baseline", str(baseline), *extra])
    return code


def record_baseline(guard: ModuleType, root: Path, baseline: Path, reason: str) -> None:
    """Write the baseline for ``root`` and assert the guard accepted it."""
    assert run_guard(guard, root, baseline, "--write-baseline", "--reason", reason) == 0
