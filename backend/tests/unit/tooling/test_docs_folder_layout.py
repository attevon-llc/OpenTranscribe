"""``docs/`` holds eight folders and two loose files, and none of its Markdown is baselined (DOC-2).

``docs/`` grew 57 loose guides and 21 folders. Most guides repeated a docs-site page or described
code that no longer exists, and a reader could not tell which. The layout is now fixed: a file under
``docs/`` sits in one of eight folders named for what it is, and the only loose files are the two
GitHub looks for there. User documentation lives in ``docs-site/docs/``.

The Markdown ratchet (``scripts/guards/baselines/markdown_lint.txt``) froze 95 entries for files
under ``docs/``. They leave by deletion or by a fix, and none comes back.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
FOLDERS = frozenset(
    {
        "agent-workflow",
        "design",
        "releases",
        "research",
        "results",
        "security",
        "upstream-patches",
        "whitepaper",
    }
)
LOOSE = frozenset({"CODE_OF_CONDUCT.md", "CONTRIBUTING.md"})
MARKDOWN_BASELINE = REPO_ROOT / "scripts" / "guards" / "baselines" / "markdown_lint.txt"


def _tracked_docs() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z", "--", "docs"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return sorted(p for p in out.split("\0") if p)


def test_docs_is_tracked() -> None:
    """The two tests below read a non-empty tree, so an empty listing cannot pass them."""
    assert len(_tracked_docs()) > 100


def test_only_two_loose_files() -> None:
    loose = sorted(p for p in _tracked_docs() if p.count("/") == 1 and p[5:] not in LOOSE)
    assert not loose, (
        f"{len(loose)} loose file(s) under docs/: move each into one of {sorted(FOLDERS)}, or "
        f"delete it if a docs-site page covers it: {loose}"
    )


def test_no_folder_outside_the_eight() -> None:
    folders = {p.split("/")[1] for p in _tracked_docs() if p.count("/") > 1}
    extra = sorted(folders - FOLDERS)
    assert not extra, f"docs/ folders outside {sorted(FOLDERS)}: {extra}"


def test_markdown_baseline_has_no_docs_entry() -> None:
    entries = sorted(
        line.split("\t", 1)[0]
        for line in MARKDOWN_BASELINE.read_text(encoding="utf-8").splitlines()
        if line.startswith("docs/")
    )
    assert not entries, (
        f"{len(entries)} markdown-lint baseline entries are under docs/: fix the Markdown and run "
        f"check_markdown_lint.py --tighten: {entries}"
    )
