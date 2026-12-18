"""``./opentr.sh --help`` is a contract: the text is pinned so a change to it is a reviewed change.

CLI-1 split ``opentr.sh`` into a dispatcher and ``scripts/cli`` modules with the help text
captured before and after; this snapshot keeps that capture as a test (plan 04, CLI-1 "Guard").
The snapshot was taken from 7ebf0aa62, the last commit before the split. Change it in the same
commit as the help text, on purpose.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
SNAPSHOT = Path(__file__).parent / "snapshots" / "opentr_help.txt"


@pytest.fixture(scope="module")
def checkout(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The script and the libraries it sources, with no .env (the help reads none)."""
    root = tmp_path_factory.mktemp("opentr-help")
    shutil.copy(REPO_ROOT / "opentr.sh", root / "opentr.sh")
    for folder in ("lib", "cli"):
        shutil.copytree(
            REPO_ROOT / "scripts" / folder,
            root / "scripts" / folder,
            ignore=shutil.ignore_patterns("__pycache__", "*.py", "*.md"),
        )
    return root


def _help(checkout: Path, *args: str) -> str:
    proc = subprocess.run(
        ["bash", "opentr.sh", *args],
        cwd=checkout,
        env={"PATH": "/usr/bin:/bin", "HOME": str(checkout), "OPENTR_NO_ENV_LINK": "1"},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return proc.stdout


@pytest.mark.parametrize("args", [(), ("help",), ("--help",), ("-h",)], ids=repr)
def test_the_help_text_matches_the_snapshot(checkout: Path, args: tuple[str, ...]) -> None:
    expected = SNAPSHOT.read_text(encoding="utf-8").rstrip("\n")
    assert len(expected.splitlines()) > 100, "the snapshot is not the full help text"
    assert _help(checkout, *args).rstrip("\n") == expected
