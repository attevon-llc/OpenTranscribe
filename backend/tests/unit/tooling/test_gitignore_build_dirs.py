"""``.gitignore`` hides build outputs, not source folders that happen to be named ``build``."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]


def _ignored(path: str) -> bool:
    result = subprocess.run(
        ["git", "-C", str(_REPO), "check-ignore", "-q", "--no-index", path],
        capture_output=True,
        check=False,
    )
    return result.returncode == 0


@pytest.mark.parametrize("path", ["scripts/build/tool.py", "scripts/dist/tool.py"])
def test_source_folders_named_build_are_not_ignored(path: str) -> None:
    assert not _ignored(path)


@pytest.mark.parametrize(
    "path",
    [
        "frontend/build/x",
        "frontend/dist/x",
        "docs-site/build/x",
        "backend/build/x",
        "build/x",
        "dist/x",
    ],
)
def test_real_build_outputs_are_ignored(path: str) -> None:
    assert _ignored(path)
