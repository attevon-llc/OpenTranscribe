"""``scripts/build/generate-cli-reference.py``: the CLI page is generated from the contract snapshot.

The release round regenerates ``contracts/current.txt`` from the scripts. A subcommand added there
(red case) must make ``--check`` fail until the page is regenerated (green case).
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPT = REPO_ROOT / "scripts" / "build" / "generate-cli-reference.py"
SNAPSHOT = REPO_ROOT / "backend" / "tests" / "unit" / "snapshots" / "contracts" / "current.txt"
PAGE = REPO_ROOT / "docs-site" / "docs" / "configuration" / "cli-reference.md"


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], capture_output=True, text=True, check=False
    )


def test_committed_page_is_current() -> None:
    result = _run("--check")
    assert result.returncode == 0, result.stderr


def test_a_new_subcommand_in_the_snapshot_fails_check_until_regenerated(tmp_path: Path) -> None:
    snapshot = tmp_path / "current.txt"
    snapshot.write_text(
        SNAPSHOT.read_text(encoding="utf-8") + "c2.subcommand zz-planted\n", encoding="utf-8"
    )
    page = tmp_path / "page.md"
    page.write_text(PAGE.read_text(encoding="utf-8"), encoding="utf-8")

    stale = _run("--check", "--snapshot", str(snapshot), "--page", str(page))
    assert stale.returncode == 1
    assert "zz-planted" in stale.stderr

    assert _run("--snapshot", str(snapshot), "--page", str(page)).returncode == 0
    assert "- `zz-planted`" in page.read_text(encoding="utf-8")
    assert _run("--check", "--snapshot", str(snapshot), "--page", str(page)).returncode == 0


def test_hand_edit_of_the_page_fails_check(tmp_path: Path) -> None:
    page = tmp_path / "page.md"
    page.write_text(PAGE.read_text(encoding="utf-8") + "\nhand edit\n", encoding="utf-8")
    assert _run("--check", "--page", str(page)).returncode == 1


@pytest.mark.parametrize("missing", ["c2.subcommand", "c3.env"])
def test_snapshot_without_a_section_is_unusable(tmp_path: Path, missing: str) -> None:
    lines = [
        x
        for x in SNAPSHOT.read_text(encoding="utf-8").splitlines()
        if not x.startswith(missing + " ")
    ]
    snapshot = tmp_path / "current.txt"
    snapshot.write_text("\n".join(lines) + "\n", encoding="utf-8")
    result = _run("--check", "--snapshot", str(snapshot), "--page", str(tmp_path / "p.md"))
    assert result.returncode == 2
    assert missing in result.stderr
