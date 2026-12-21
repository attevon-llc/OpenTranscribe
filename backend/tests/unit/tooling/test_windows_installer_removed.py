"""The native Windows installer left in 0.7.0; nothing may point a reader or a script at it again.

Windows installs go through WSL 2 with ``setup-opentranscribe.sh``
(``docs-site/docs/installation/windows-wsl.md``). History still names the removed files: the
changelog, the hardening records, the parity ledgers. The docs redirect names the old page URL so
that it keeps working.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]

REMOVED_PATHS = (
    "deploy/windows-installer",
    "scripts/build/build-windows-installer.sh",
    "docs-site/docs/installation/offline-windows-installer.md",
)
REFERENCE = (
    r"deploy/windows-installer|build-windows-installer|offline-windows-installer"
    r"|windows-package-attached|run_opentranscribe\.bat|uninstall_opentranscribe\.bat"
    r"|installer\.iss|check-prerequisites\.ps1|generate-secrets\.ps1"
)
#: Records of what the tree used to hold, and the move tool's synthetic path examples.
HISTORY = (
    "CHANGELOG.md",
    "docs/design/",
    "backend/tests/parity/ledger/",
    "backend/tests/.test_durations",
    "backend/tests/unit/tooling/test_apply_move_map_gaps.py",
    "backend/tests/unit/tooling/test_windows_installer_removed.py",
)
REDIRECT = "  ['installation/offline-windows-installer', 'installation/windows-wsl'],"


def references(lines: list[str]) -> list[str]:
    """The ``path:line:text`` lines of ``git grep`` that are neither history nor the redirect."""
    found = []
    for line in lines:
        path, _, text = line.split(":", 2)
        if path.startswith(HISTORY):
            continue
        if path == "docs-site/docusaurus.config.ts" and text == REDIRECT:
            continue
        found.append(line)
    return found


def test_the_installer_files_are_gone() -> None:
    assert [rel for rel in REMOVED_PATHS if (REPO_ROOT / rel).exists()] == []


def test_no_tracked_file_points_at_the_removed_installer() -> None:
    done = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "grep", "-I", "-n", "-E", REFERENCE],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, "the history files name it, so git grep must match something"
    assert references(done.stdout.splitlines()) == []


def test_a_reference_outside_history_is_reported() -> None:
    planted = [
        "README.md:1:run scripts/build/build-windows-installer.sh",
        "docs-site/docusaurus.config.ts:9:  href: 'installation/offline-windows-installer',",
        "CHANGELOG.md:3:removed deploy/windows-installer",
        f"docs-site/docusaurus.config.ts:7:{REDIRECT}",
    ]
    assert references(planted) == planted[:2]
    assert all(re.search(REFERENCE, line) for line in planted)


def test_the_old_docs_page_redirects_to_the_wsl_page() -> None:
    config = (REPO_ROOT / "docs-site" / "docusaurus.config.ts").read_text(encoding="utf-8")
    assert REDIRECT in config.splitlines()
