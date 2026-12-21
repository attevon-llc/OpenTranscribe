"""``safe-precommit.sh`` refreshes the git index before pre-commit reads it.

A worktree straight from ``git worktree add`` has a "racily clean" index, so each of the two
``git diff`` runs pre-commit makes per hook re-hashes the whole tree (13 s against 2 s on a
one-file run). A caller that runs many legs at once brings its own ``OT_PRECOMMIT_LOCK``; the
wrapper leaves the index alone then, so the legs cannot collide on ``index.lock``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.unit.tooling._pipeline_pkg import ROOT

pytestmark = pytest.mark.unit


def _run_wrapper(tmp_path: Path, own_lock: bool) -> list[str]:
    """Run a copy of the wrapper in a throwaway repo; returns what it ran, in order."""
    repo = tmp_path / "repo"
    (repo / "scripts" / "dev").mkdir(parents=True)
    shutil.copy(ROOT / "scripts" / "dev" / "safe-precommit.sh", repo / "scripts" / "dev")
    log = tmp_path / "calls.log"
    real_git = shutil.which("git")
    assert real_git is not None
    fakes = {
        repo / "backend" / "venv" / "bin" / "pre-commit": 'echo "pre-commit $*" >>"$LOG"\n',
        tmp_path / "bin" / "git": f'echo "git $*" >>"$LOG"\nexec "{real_git}" "$@"\n',
    }
    for path, body in fakes.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/bin/bash\n{body}")
        path.chmod(0o755)
    subprocess.run([real_git, "init", "-q", str(repo)], check=True, capture_output=True)
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("GIT_") and k not in ("OT_PRECOMMIT_LOCK", "SAFE_PRECOMMIT_DRY_RUN")
    }
    env |= {"PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", "LOG": str(log)}
    env["OT_MUTATION_OUT_DIR"] = str(tmp_path / "mutation")
    if own_lock:
        env["OT_PRECOMMIT_LOCK"] = str(tmp_path / "leg.lock")
    subprocess.run(
        [str(repo / "scripts" / "dev" / "safe-precommit.sh"), "run", "--files", "a"],
        env=env,
        check=True,
        capture_output=True,
        timeout=60,
    )
    return log.read_text().splitlines()


def test_the_index_is_refreshed_before_pre_commit_runs(tmp_path: Path) -> None:
    calls = _run_wrapper(tmp_path, own_lock=False)
    refresh = next(i for i, c in enumerate(calls) if c.endswith("update-index -q --refresh"))
    assert refresh < calls.index("pre-commit run --files a")


def test_a_caller_with_its_own_lock_keeps_the_index_untouched(tmp_path: Path) -> None:
    calls = _run_wrapper(tmp_path, own_lock=True)
    assert "pre-commit run --files a" in calls
    assert not [c for c in calls if "update-index" in c]
