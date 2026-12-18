"""`scripts/dev/orphan_check.py` must flag orphans from a fake /proc and stay quiet on a clean one.

The fixture builds the files the detector reads (uptime, <pid>/stat, cmdline, cwd, exe, cgroup),
so the real detection code runs; only the kernel is replaced. The shell wrapper is exercised for
`--help` and the usage-error exit code.
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[3]
ROOT = "/repo"
LIVE = {f"{ROOT}/.claude/worktrees/live"}
UPTIME = 100_000.0
HZ = 100

sys.path.insert(0, str(REPO / "scripts"))
import orphan_check as oc


def add_proc(
    proc: Path,
    pid: int,
    *,
    ppid: int = 500,
    age_s: float = 10,
    cpu_s: float = 0,
    comm: str = "work",
    cwd: str = "/",
    exe: str = "/usr/bin/work",
    cmd: str = "work",
    cgroup: str = "0::/user.slice",
) -> None:
    d = proc / str(pid)
    d.mkdir()
    start = int((UPTIME - age_s) * HZ)
    ticks = int(cpu_s * HZ)
    # fields after ')': state ppid ... utime(14) stime(15) ... starttime(22) vsize rss(24)
    tail = ["S", str(ppid)] + ["0"] * 9 + [str(ticks), "0"] + ["0"] * 6 + [str(start), "0", "256"]
    (d / "stat").write_text(f"{pid} ({comm}) " + " ".join(tail))
    (d / "cmdline").write_text(cmd.replace(" ", "\0"))
    (d / "cgroup").write_text(cgroup)
    os.symlink(cwd, d / "cwd")
    os.symlink(exe, d / "exe")


@pytest.fixture
def proc(tmp_path: Path) -> Path:
    root = tmp_path / "proc"
    root.mkdir()
    (root / "uptime").write_text(f"{UPTIME} 0\n")
    # an innocent process of ours: young, parented normally
    add_proc(root, 10, cwd=f"{ROOT}/.claude/worktrees/live", cmd=f"{ROOT}/scripts/x.sh")
    # an unrelated process far older than max-age
    add_proc(root, 11, age_s=90_000, cwd="/home/other", cmd="/usr/bin/vim")
    # an operator shell sitting in the repo root: not ours to judge
    add_proc(root, 12, age_s=90_000, comm="bash", cwd=ROOT, cmd="bash")
    # a repo process inside a container: its cgroup says so
    add_proc(root, 13, age_s=90_000, cmd=f"{ROOT}/scripts/y.sh", cgroup="0::/docker/" + "a" * 64)
    return root


def run_scan(proc: Path, **kw: float) -> list[Any]:
    found: list[Any] = oc.scan(proc, ROOT, LIVE, os.getuid(), set(), clk_tck=HZ, page_kib=4, **kw)
    return found


def test_a_clean_proc_reports_nothing(proc: Path) -> None:
    assert run_scan(proc) == []


def test_a_deleted_cwd_is_reported(proc: Path) -> None:
    add_proc(proc, 20, cwd=f"{ROOT}/.claude/worktrees/gone (deleted)", cmd=f"{ROOT}/scripts/z")
    found = {p.pid: p for p in run_scan(proc)}
    assert set(found) == {20}
    assert any(r.startswith("a:") for r in found[20].reasons)


def test_a_worktree_git_no_longer_lists_is_reported(proc: Path) -> None:
    add_proc(proc, 21, cwd=f"{ROOT}/.claude/worktrees/removed", cmd="cargo test")
    assert [p.pid for p in run_scan(proc)] == [21]


def test_a_reparented_repo_binary_is_reported_once_old_enough(proc: Path) -> None:
    exe = f"{ROOT}/.claude/tmp/cargo-target/x/debug/ot-demux-child"
    add_proc(proc, 22, ppid=1, age_s=3_600, cpu_s=3_500, exe=exe, cmd=exe)
    add_proc(proc, 23, ppid=1, age_s=5, exe=exe, cmd=exe)  # just started: below the threshold
    found = run_scan(proc)
    assert [p.pid for p in found] == [22]
    assert found[0].reasons[0].startswith("b:")
    assert found[0].cpu_pct == pytest.approx(97.2, abs=0.1)


def test_an_old_repo_process_is_reported_unless_allowlisted(proc: Path) -> None:
    cmd = f"{ROOT}/scripts/long.sh"
    add_proc(proc, 24, age_s=7 * 3600, cmd=cmd)
    add_proc(proc, 25, age_s=7 * 3600, comm="claude", cmd=cmd)
    assert [p.pid for p in run_scan(proc)] == [24]
    assert [p.pid for p in run_scan(proc, max_age_s=10 * 3600)] == []


def test_throwaway_containers_are_reported_by_age_or_missing_owner() -> None:
    now = datetime(2026, 12, 5, 12, tzinfo=UTC)

    def row(project: str, age_h: float) -> dict[str, str]:
        started = (now - timedelta(hours=age_h)).strftime("%Y-%m-%dT%H:%M:%S.000000000Z")
        return {"id": "f" * 64, "name": f"/{project}-db-1", "project": project, "started": started}

    rows = [
        row("otfresh-old", 8),
        row("otbench-owned", 1),
        row("ot-testdb-orphan", 1),
        row("opentranscribe", 100),  # the live stack: never ours to report
    ]
    got = oc.containers_to_report(rows, "docker compose -p otbench-owned up", now, 6 * 3600, 300)
    assert {c.project for c in got} == {"otfresh-old", "ot-testdb-orphan"}


def test_the_wrapper_has_help_and_a_usage_exit_code() -> None:
    script = str(REPO / "scripts" / "dev" / "orphan-check.sh")
    helped = subprocess.run([script, "--help"], capture_output=True, text=True, timeout=30)
    assert helped.returncode == 0 and "REPORTS ONLY" in helped.stdout
    bad = subprocess.run([script, "--bogus"], capture_output=True, text=True, timeout=30)
    assert bad.returncode == 2
