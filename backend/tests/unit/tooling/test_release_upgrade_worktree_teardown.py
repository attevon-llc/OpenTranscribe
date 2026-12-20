"""test-upgrade.sh's per-FROM git worktree is unregistered on every exit path.

Phase 03 runs ``git worktree add`` under TEST_ROOT. Deleting the directory (or, with
``OT_RELEASE_TEST_KEEP_EVIDENCE=1``, only ``install/``) leaves the registration in the repo, and a
run that is killed never reaches ``gr_cleanup`` at all. The real ``lib/guardrails.sh`` runs here
against a throwaway repository under ``tmp_path``; a worktree the scenario did not create must
survive every mode.
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

from tests.unit.support._shell_extract import script_text

_REPO_ROOT = Path(__file__).resolve().parents[4]
_RELEASE_TESTS = _REPO_ROOT / "scripts" / "release-tests"
_GUARDRAILS = _RELEASE_TESTS / "lib" / "guardrails.sh"
_BASH = shutil.which("bash") or "/bin/bash"
_GIT = shutil.which("git") or "/usr/bin/git"


def _git(*argv: str) -> str:
    return subprocess.run(  # fixed argv
        [_GIT, "-c", "user.email=t@example.invalid", "-c", "user.name=t", *argv],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    ).stdout


def _setup(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    """Return (repo, test_root, scenario_worktree, foreign_worktree)."""
    repo = tmp_path / "repo"
    _git("init", "-q", str(repo))
    _git("-C", str(repo), "commit", "-q", "--allow-empty", "-m", "seed")
    root = tmp_path / "runs" / "ot-reltest-upgrade-1"
    root.mkdir(parents=True)
    mine = root / "worktree-v0.0.1"
    foreign = tmp_path / "somebody-elses-worktree"
    _git("-C", str(repo), "worktree", "add", "-q", "--detach", str(mine))
    _git("-C", str(repo), "worktree", "add", "-q", "--detach", str(foreign))
    return repo, root, mine, foreign


def _registered(repo: Path) -> str:
    return _git("-C", str(repo), "worktree", "list", "--porcelain")


def _bash(repo: Path, root: Path, body: str, **extra: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "REPO_ROOT": str(repo), "TEST_ROOT": str(root), **extra}
    return subprocess.run(  # fixed argv: bash sourcing the repo's guardrails
        [_BASH, "-c", f'source "{_GUARDRAILS}"; trap - EXIT; {body}'],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


@pytest.mark.unit
def test_removing_a_roots_worktrees_leaves_a_foreign_one(tmp_path: Path) -> None:
    repo, root, mine, foreign = _setup(tmp_path)
    done = _bash(repo, root, 'gr_remove_worktrees_under "$TEST_ROOT"')
    assert done.returncode == 0, done.stderr
    listing = _registered(repo)
    assert str(mine) not in listing
    assert str(foreign) in listing


@pytest.mark.unit
def test_a_registration_whose_directory_is_gone_is_dropped(tmp_path: Path) -> None:
    repo, root, mine, foreign = _setup(tmp_path)
    shutil.move(str(mine), str(tmp_path / "moved-away"))
    _bash(repo, root, 'gr_remove_worktrees_under "$TEST_ROOT"')
    listing = _registered(repo)
    assert str(mine) not in listing and str(foreign) in listing


@pytest.mark.unit
def test_keep_evidence_cleanup_unregisters_the_worktree_and_keeps_the_report(
    tmp_path: Path,
) -> None:
    repo, root, mine, foreign = _setup(tmp_path)
    (root / "REPORT.md").write_text("| PASS | x |\n", encoding="utf-8")
    (root / "install").mkdir()
    _bash(
        repo,
        root,
        "docker() { return 0; }; export -f docker; OT_RELEASE_TEST_KEEP_EVIDENCE=1 gr_cleanup 0",
        TEST_SCENARIO="x",
        TEST_PROJECT_NAME="ot-reltest-x",
        TEST_LABEL="a=b",
        TEST_PORTS="",
        OT_RELEASE_TEST_ALLOW_PATH="1",
        GR_STOCK_PROJECT="otpytestwt",
        GR_OWNED_STAMP=str(tmp_path / "stamp"),
    )
    listing = _registered(repo)
    assert str(mine) not in listing and str(foreign) in listing
    assert (root / "REPORT.md").is_file() and not (root / "install").exists()


@pytest.mark.unit
def test_a_hop_cleanup_also_sweeps_its_sibling_hops(tmp_path: Path) -> None:
    repo, root, mine, foreign = _setup(tmp_path)
    hop = root / "from-v0.0.1"
    hop.mkdir()
    other = root / "from-v0.0.2" / "worktree-v0.0.2"
    other.parent.mkdir()
    _git("-C", str(repo), "worktree", "add", "-q", "--detach", str(other))
    _bash(
        repo,
        hop,
        "docker() { return 0; }; export -f docker; gr_cleanup 0",
        TEST_SCENARIO="x",
        TEST_PROJECT_NAME="ot-reltest-x",
        TEST_LABEL="a=b",
        TEST_PORTS="",
        OT_RELEASE_TEST_ALLOW_PATH="1",
        GR_STOCK_PROJECT="otpytestwt",
        GR_OWNED_STAMP=str(tmp_path / "stamp"),
    )
    listing = _registered(repo)
    assert str(mine) not in listing and str(other) not in listing
    assert str(foreign) in listing


@pytest.mark.unit
@pytest.mark.parametrize("exit_mode", ["pass", "fail"])
def test_the_exit_check_unregisters_on_a_normal_and_a_failing_exit(
    tmp_path: Path, exit_mode: str
) -> None:
    repo, root, mine, foreign = _setup(tmp_path)
    code = "0" if exit_mode == "pass" else "7"
    done = _bash(
        repo,
        root,
        f'_drop() {{ gr_remove_worktrees_under "$TEST_ROOT"; }}; gr_register_exit_check _drop; exit {code}',
    )
    assert done.returncode == int(code), done.stderr
    listing = _registered(repo)
    assert str(mine) not in listing and str(foreign) in listing


def _parked_in_wait(pid: int, timeout_s: float = 20.0) -> None:
    """Block until the shell is asleep (in ``wait``), not forking or printing.

    A signal that lands while bash is still between ``echo ready`` and ``wait`` is held until the
    foreground step ends, which under load was the whole ``sleep 30`` and timed the test out
    (run 5, ``[1]`` = SIGHUP). Two sleeping samples in a row, with the child already forked, mean
    the shell is parked.
    """
    deadline = time.monotonic() + timeout_s
    asleep = 0
    while time.monotonic() < deadline:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        state = stat.rsplit(")", 1)[1].split()[0]
        asleep = asleep + 1 if state == "S" else 0
        if asleep >= 2:
            return
        time.sleep(0.05)
    raise AssertionError(f"the shell never parked in wait (last state {state!r})")


@pytest.mark.unit
@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP])
def test_the_exit_check_unregisters_when_the_run_is_signalled(tmp_path: Path, sig: int) -> None:
    repo, root, mine, foreign = _setup(tmp_path)
    env = {**os.environ, "REPO_ROOT": str(repo), "TEST_ROOT": str(root)}
    body = (
        f'source "{_GUARDRAILS}"; trap - EXIT; '
        '_drop() { gr_remove_worktrees_under "$TEST_ROOT"; }; gr_register_exit_check _drop; '
        "sleep 30 & echo ready; wait"
    )
    proc = subprocess.Popen(  # fixed argv
        [_BASH, "-c", body], env=env, stdout=subprocess.PIPE, text=True
    )
    try:
        assert proc.stdout is not None and proc.stdout.readline().strip() == "ready"
        _parked_in_wait(proc.pid)
        os.kill(proc.pid, sig)
        proc.wait(timeout=30)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    listing = _registered(repo)
    assert str(mine) not in listing and str(foreign) in listing


@pytest.mark.unit
def test_test_upgrade_registers_the_exit_check_and_can_recreate_the_worktree() -> None:
    source = script_text(_RELEASE_TESTS / "test-upgrade.sh")
    assert re.search(r"^gr_register_exit_check _ut_drop_worktrees\b", source, re.M)
    assert re.search(
        r'^_ut_drop_worktrees\(\) \{ gr_remove_worktrees_under "\$TEST_ROOT"; \}$', source, re.M
    )
    # resumed runs read the worktree in later phases, so it is re-created before phase 03
    assert re.search(r"^ut_ensure_from_worktree\nphase 03 ", source, re.M)
