"""Where the git-ignored ``benchmark/`` tree lives: the main checkout, never a worktree."""

from __future__ import annotations

import subprocess
from pathlib import Path


def main_checkout(repo: Path) -> Path:
    """The main checkout: the parent of git's common dir, so it holds from any worktree."""
    common = subprocess.run(
        ['git', '-C', str(repo), 'rev-parse', '--path-format=absolute', '--git-common-dir'],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout.strip()
    return Path(common).parent
