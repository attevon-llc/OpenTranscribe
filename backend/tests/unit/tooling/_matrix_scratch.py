"""A committed, clean scratch repository holding the real ``test-matrix.sh`` and what it reads.

Shared by the matrix tests that drive the real dispatcher end to end (status.tsv, REPORT.md, the
leg-2a frontend decision) without touching this checkout's ``.test-matrix/`` or running a leg.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
MATRIX = REPO / "scripts" / "test" / "test-matrix.sh"
_DOCS = REPO / "docs-site" / "docs" / "developer-guide"
_GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]


def git(root: Path, *args: str) -> str:
    """Run git in ``root`` and return its stdout, stripped."""
    done = subprocess.run(
        [*_GIT, *args], cwd=root, capture_output=True, text=True, check=True, timeout=60
    )
    return done.stdout.strip()


def scratch_repo(tmp_path: Path, replace: dict[str, str] | None = None) -> Path:
    """Copy the dispatcher (with ``replace`` applied to its text), its libraries, the workflow it
    reads and its two doc pages into a fresh repo, and commit them."""
    root = tmp_path / "repo"
    (root / "scripts" / "lib").mkdir(parents=True)
    (root / "scripts" / "test").mkdir()
    script = MATRIX.read_text(encoding="utf-8")
    for old, new in (replace or {}).items():
        assert old in script, f"fixture is stale: {old!r} is not in test-matrix.sh"
        script = script.replace(old, new)
    (root / "scripts" / "test" / "test-matrix.sh").write_text(script, encoding="utf-8")
    for lib in ("stack-target.sh", "log.sh"):
        shutil.copy(REPO / "scripts" / "lib" / lib, root / "scripts" / "lib")
    (root / ".github" / "workflows").mkdir(parents=True)
    shutil.copy(REPO / ".github" / "workflows" / "pre-commit.yml", root / ".github" / "workflows")
    docs = root / "docs-site" / "docs" / "developer-guide"
    docs.mkdir(parents=True)
    for page in ("full-test-matrix.md", "test-matrix-prod.md"):
        shutil.copy(_DOCS / page, docs)
    (root / ".gitignore").write_text(".test-matrix/\n", encoding="utf-8")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "scratch")
    return root


def run_matrix(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run the scratch dispatcher with ``args``."""
    return subprocess.run(
        ["bash", "scripts/test/test-matrix.sh", *args],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=120,
    )
