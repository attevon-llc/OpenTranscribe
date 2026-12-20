"""`20-bump.sh` on a tree that already carries the version must write nothing and commit nothing.

Once the version sources say vX.Y.Z and CHANGELOG.md has its `## [X.Y.Z]` section, running the stage
again used to be refused as "not an increase" (and, past that check, would have inserted a second
`## [X.Y.Z]` section and committed after the tested tree). The stage is now a no-op that records every
criterion as passed, and fails only when bookkeeping is still owed: `[Unreleased]` entries, or a
roadmap snapshot that differs from the tracker.

The test runs the real script in a scratch copy of the five version sources; the consistency checker
and the roadmap generator (which needs `gh`) are stubs, since this test is about the stage's own logic.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
VERSION = "v0.7.0"
SEMVER = "0.7.0"
CHANGELOG = """# Changelog

## [Unreleased]

## [0.7.0] - 2026-12-08

### Added

- something
"""
CHANGELOG_PENDING = CHANGELOG.replace(
    "## [Unreleased]\n", "## [Unreleased]\n\n### Fixed\n\n- an entry\n"
)
CHART = f'apiVersion: v2\nname: opentranscribe\nversion: 0.1.0\nappVersion: "{VERSION}"\n'
STUB_OK = "import sys\nsys.exit(0)\n"
STUB_DIFFERS = "import sys\nsys.exit(2)\n"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    for rel in ("scripts/release", "scripts/release-tests/lib", "scripts/lib"):
        shutil.copytree(REPO_ROOT / rel, root / rel, ignore=shutil.ignore_patterns("__pycache__"))
    _write(root, "VERSION", f"{VERSION}\n")
    _write(root, "pyproject.toml", f'[project]\nname = "x"\nversion = "{SEMVER}"\n')
    _write(
        root, "frontend/package.json", json.dumps({"name": "x", "version": SEMVER}, indent=2) + "\n"
    )
    _write(
        root,
        "frontend/package-lock.json",
        json.dumps({"version": SEMVER, "packages": {"": {"version": SEMVER}}}),
    )
    _write(root, "deploy/helm/opentranscribe/Chart.yaml", CHART)
    _write(root, "CHANGELOG.md", CHANGELOG)
    _write(root, "docs-site/src/data/roadmap.json", "{}\n")
    _write(root, "scripts/release/check-version-consistency.py", STUB_OK)
    _write(root, "scripts/build/generate-roadmap.py", STUB_OK)
    _git(root, "init", "-q")
    _git(root, "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A")
    _git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
    return root


def _bump(root: Path) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "PATH": f"{Path(sys.executable).parent}:{os.environ['PATH']}",
        "JSON_OUT": "true",
    }
    env.pop("RELEASE_VERSION", None)
    return subprocess.run(
        ["bash", str(root / "scripts/release/20-bump.sh"), VERSION],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_a_tree_already_at_the_version_is_left_untouched(tree: Path) -> None:
    head = _git(tree, "rev-parse", "HEAD")
    done = _bump(tree)
    assert done.returncode == 0, done.stdout + done.stderr
    assert (tree / "CHANGELOG.md").read_text(encoding="utf-8").count(f"## [{SEMVER}]") == 1
    assert _git(tree, "status", "--porcelain") == ""
    assert _git(tree, "rev-parse", "HEAD") == head
    payload = json.loads(done.stdout.strip().splitlines()[-1])
    assert payload["status"] == "pass"
    assert payload["criteria"]
    assert all(f"already at {VERSION}" in c["detail"] for c in payload["criteria"])


def test_unreleased_entries_still_owed_fail_the_stage(tree: Path) -> None:
    _write(tree, "CHANGELOG.md", CHANGELOG_PENDING)
    done = _bump(tree)
    assert done.returncode == 1
    assert "Unreleased" in done.stdout + done.stderr


def test_a_stale_roadmap_snapshot_fails_the_stage(tree: Path) -> None:
    _write(tree, "scripts/build/generate-roadmap.py", STUB_DIFFERS)
    done = _bump(tree)
    assert done.returncode == 1
    assert "generate-roadmap.py" in done.stdout + done.stderr
