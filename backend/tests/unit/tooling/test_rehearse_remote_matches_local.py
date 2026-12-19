"""The rehearsal refuses a release branch whose origin copy is not the local commit.

``65-rehearse.sh`` only checked that the branch EXISTS on origin. The scenarios install by
downloading the branch from origin, so a branch that lagged the local commit was rehearsed with
old deployment files while the ledger recorded the rehearsal against HEAD. The real
``remote-matches-local`` block runs here against a throwaway origin.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
STAGE = ROOT / "scripts" / "release" / "65-rehearse.sh"
BRANCH = "release/v9.9.9"


def _block() -> str:
    text = STAGE.read_text(encoding="utf-8")
    start = text.index("# --- BEGIN remote-matches-local ---")
    end = text.index("# --- END remote-matches-local ---")
    return text[start:end]


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _repo_with_origin(tmp_path: Path) -> Path:
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", "-q", str(origin))
    work = tmp_path / "work"
    _git(tmp_path, "init", "-q", "-b", BRANCH, str(work))
    _git(work, "config", "user.email", "test@example.invalid")
    _git(work, "config", "user.name", "test")
    _git(work, "remote", "add", "origin", str(origin))
    (work / "f").write_text("1\n")
    _git(work, "add", "f")
    _git(work, "commit", "-q", "-m", "one")
    _git(work, "push", "-q", "origin", BRANCH)
    return work


def _check(work: Path) -> subprocess.CompletedProcess[str]:
    snippet = (
        f'RED=""; NC=""; REPO_ROOT="{work}"\n{_block()}\nrehearse_remote_matches_local "{BRANCH}"\n'
    )
    return subprocess.run(["bash", "-c", snippet], capture_output=True, text=True, timeout=60)


def test_a_pushed_branch_at_the_local_commit_passes(tmp_path: Path):
    work = _repo_with_origin(tmp_path)

    assert _check(work).returncode == 0


def test_a_branch_ahead_of_origin_is_refused(tmp_path: Path):
    work = _repo_with_origin(tmp_path)
    (work / "f").write_text("2\n")
    _git(work, "commit", "-q", "-am", "two")

    proc = _check(work)

    assert proc.returncode == 1
    assert "push first" in proc.stderr
    assert _git(work, "rev-parse", "HEAD") in proc.stderr


def test_the_stage_runs_the_check_after_the_existence_check():
    # The check sits in rehearse_prepare_source, in the scenario units 65-rehearse.sh sources.
    text = STAGE.with_name("rehearse-scenarios.sh").read_text(encoding="utf-8")
    exists = text.index('ls-remote --exit-code --heads origin "$TO_BRANCH"')
    matches = text.index('rehearse_remote_matches_local "$TO_BRANCH"')

    assert exists < matches < text.index("export TO_BRANCH")
