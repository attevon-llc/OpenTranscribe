"""Tracked files must not default scratch output to one maintainer's private directory.

``~/ot-cleanup-work`` is a layout of a single host. Code that writes there leaves a stray
folder in a user's home directory, and docs that name it describe a machine nobody else has.
The host-neutral convention is ``${XDG_CACHE_HOME:-$HOME/.cache}/opentranscribe/<thing>``,
overridable by an environment variable. Historical design records (``docs/design/``) and the
changelog are exempt: they describe what happened, not what a user should run.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
NEEDLE = "ot-cleanup-work"
EXEMPT_PREFIXES = ("docs/design/",)
EXEMPT_FILES = {
    "CHANGELOG.md",
    # The mutation baseline ledger is a dated measurement record, not guidance.
    "scripts/test/mutation-baselines.tsv",
    # This guard names the string it forbids.
    "backend/tests/unit/tooling/test_no_private_scratch_path.py",
}


def _tracked_files() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=REPO, check=True, capture_output=True, text=True
    ).stdout
    return [p for p in out.split("\0") if p]


def test_no_tracked_file_names_the_private_scratch_directory() -> None:
    offenders = []
    for rel in _tracked_files():
        if rel in EXEMPT_FILES or rel.startswith(EXEMPT_PREFIXES):
            continue
        path = REPO / rel
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for lineno, line in enumerate(text.splitlines(), 1):
            if NEEDLE in line:
                offenders.append(f"{rel}:{lineno}")
    assert not offenders, (
        f"{NEEDLE} is a private host layout; use "
        "${XDG_CACHE_HOME:-$HOME/.cache}/opentranscribe/<thing>: " + ", ".join(offenders)
    )
