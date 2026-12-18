#!/usr/bin/env python3
"""Report (never kill) orphaned or stuck processes and throwaway containers of this repo.

Detection lives here so it can run against a fake ``/proc`` in tests; ``scripts/dev/orphan-check.sh``
is the entry point and documents the rules. Read-only by construction: this module has no
signalling code, and the only external commands it runs are ``git worktree list`` and
``docker ps`` / ``docker inspect``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_MAX_AGE_S = 6 * 3600
DEFAULT_ORPHAN_AGE_S = 300
CMD_WIDTH = 160

# Repo-relative trees whose binaries and scripts are ours; a process running from one of them
# and re-parented to init is an orphan once old enough (rule b).
REPO_TREES = (
    '.claude/tmp/cargo-target/',
    '.claude/worktrees/',
    'tools/engine-spikes/',
    'scripts/',
)
CONTAINER_CGROUP_RE = re.compile(r'docker-[0-9a-f]{12,}|/docker/|containerd|kubepods|libpod-')
THROWAWAY_PROJECT_RE = re.compile(r'^(otfresh-|otbench-|ot-testdb-)')

# (regex on comm, reason). Only processes that legitimately outlive max-age belong here.
ALLOWLIST: tuple[tuple[str, str], ...] = (
    (r'^claude$', "interactive Claude Code session; lives as long as the operator's session"),
    (r'^rust-analyzer', 'editor language server, long-lived by design'),
    (r'^(code|code-server|node)$', 'editor / dev server whose cwd is in the repo'),
    (r'^(tmux|screen|sshd|bash|zsh|sh)$', "an operator's login/multiplexer shell"),
)


@dataclass
class Proc:
    """One process, as read from /proc."""

    pid: int
    ppid: int
    age_s: float
    cpu_pct: float
    rss_kib: int
    comm: str
    cwd: str
    exe: str
    cmdline: str
    reasons: list[str] = field(default_factory=list)


@dataclass
class Container:
    """A throwaway compose container that looks forgotten."""

    id: str
    name: str
    project: str
    age_s: float
    reasons: list[str] = field(default_factory=list)


def _read(path: Path) -> str:
    try:
        return path.read_text(errors='replace')
    except OSError:
        return ''


def _link(path: Path) -> str:
    try:
        return str(Path(path).readlink())
    except OSError:
        return ''


def read_proc(pid_dir: Path, uptime_s: float, clk_tck: int, page_kib: int) -> Proc | None:
    """Parse one /proc/<pid> directory; None if it vanished or is unreadable."""
    stat = _read(pid_dir / 'stat')
    if not stat:
        return None
    # comm may hold spaces and parens: split on the LAST ')'.
    head, _, tail = stat.rpartition(')')
    comm = head.partition('(')[2]
    fields = tail.split()
    try:
        ppid = int(fields[1])
        utime, stime = int(fields[11]), int(fields[12])
        start = int(fields[19])
        rss_pages = int(fields[21])
    except (IndexError, ValueError):
        return None
    age = max(uptime_s - start / clk_tck, 0.0)
    cpu = ((utime + stime) / clk_tck) / age * 100 if age > 0 else 0.0
    cmdline = _read(pid_dir / 'cmdline').replace('\0', ' ').strip() or f'[{comm}]'
    return Proc(
        pid=int(pid_dir.name),
        ppid=ppid,
        age_s=age,
        cpu_pct=round(cpu, 1),
        rss_kib=rss_pages * page_kib,
        comm=comm,
        cwd=_link(pid_dir / 'cwd'),
        exe=_link(pid_dir / 'exe'),
        cmdline=cmdline,
    )


def in_container(pid_dir: Path) -> bool:
    """True if the process runs inside a container (its cgroup says so)."""
    return bool(CONTAINER_CGROUP_RE.search(_read(pid_dir / 'cgroup')))


def allowlisted(proc: Proc) -> str | None:
    """Reason this process may outlive max-age, if any."""
    for pattern, reason in ALLOWLIST:
        if re.search(pattern, proc.comm):
            return reason
    return None


def runs_from_repo(proc: Proc, repo_root: str) -> bool:
    """Return True if cwd, exe or command line is inside one of our trees.

    Not merely the repo root:
    an operator's shell or editor sitting in the checkout is not ours to judge).
    """
    haystack = ' '.join([proc.cwd, proc.exe, proc.cmdline])
    return any(f'{repo_root}/{tree}' in haystack for tree in REPO_TREES)


def classify(
    proc: Proc,
    repo_root: str,
    live_worktrees: set[str],
    max_age_s: float,
    orphan_age_s: float,
    reapers: set[int],
) -> list[str]:
    """Return the rules (a/b/c) this repo process trips; empty means fine."""
    paths = [p for p in (proc.cwd, proc.exe) if p]
    haystack = ' '.join([*paths, proc.cmdline])
    worktree_re = re.compile(re.escape(repo_root) + r'/\.claude/worktrees/[\w.\-]+')
    reasons: list[str] = []
    # (a) deleted cwd/exe, or a worktree that git no longer lists.
    if any(p.endswith(' (deleted)') for p in paths):
        reasons.append('a: cwd or exe is a deleted path')
    for match in worktree_re.finditer(haystack):
        root = match.group(0)
        if root not in live_worktrees:
            reasons.append(f'a: worktree {root} is not in `git worktree list`')
            break
    # (b) runs from our trees, re-parented to init/subreaper, old enough.
    if proc.ppid in reapers and proc.age_s > orphan_age_s:
        reasons.append(f'b: re-parented to PID {proc.ppid}, age {int(proc.age_s)}s')
    # (c) too old, unless allowlisted.
    if proc.age_s > max_age_s and not allowlisted(proc):
        reasons.append(f'c: older than max-age ({int(max_age_s)}s)')
    return reasons


def scan(
    proc_root: Path,
    repo_root: str,
    live_worktrees: set[str],
    uid: int,
    skip_pids: set[int],
    max_age_s: float = DEFAULT_MAX_AGE_S,
    orphan_age_s: float = DEFAULT_ORPHAN_AGE_S,
    clk_tck: int = 100,
    page_kib: int = 4,
) -> list[Proc]:
    """List this user's repo processes that trip a rule."""
    uptime_s = float(_read(proc_root / 'uptime').split()[0])
    found: list[Proc] = []
    procs: list[tuple[Path, Proc]] = []
    for pid_dir in proc_root.iterdir():
        if not pid_dir.name.isdigit() or int(pid_dir.name) in skip_pids:
            continue
        try:
            if pid_dir.stat().st_uid != uid:
                continue
        except OSError:
            continue
        proc = read_proc(pid_dir, uptime_s, clk_tck, page_kib)
        if proc is not None:
            procs.append((pid_dir, proc))
    by_pid = {p.pid: p for _, p in procs}
    # PID 1 and the user's systemd (a subreaper) adopt orphans.
    reapers = {1} | {p.pid for p in by_pid.values() if p.comm == 'systemd'}
    for pid_dir, proc in procs:
        if not runs_from_repo(proc, repo_root) or in_container(pid_dir):
            continue
        proc.reasons = classify(proc, repo_root, live_worktrees, max_age_s, orphan_age_s, reapers)
        if proc.reasons:
            found.append(proc)
    return found


def own_ancestry(proc_root: Path, pid: int) -> set[int]:
    """This process and every ancestor: never reported against themselves."""
    chain = {pid}
    while pid > 1:
        stat = _read(proc_root / str(pid) / 'stat')
        try:
            pid = int(stat.rpartition(')')[2].split()[1])
        except (IndexError, ValueError):
            break
        chain.add(pid)
    return chain


def live_worktree_paths(repo_root: str) -> set[str]:
    """Worktree paths `git worktree list` knows."""
    out = subprocess.run(
        ['git', '-C', repo_root, 'worktree', 'list', '--porcelain'],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    ).stdout
    return {line.split(' ', 1)[1] for line in out.splitlines() if line.startswith('worktree ')}


def main_repo_root() -> str:
    """The main checkout (parent of the shared .git dir), even from a worktree."""
    here = Path(__file__).resolve().parent
    out = subprocess.run(
        ['git', '-C', str(here), 'rev-parse', '--path-format=absolute', '--git-common-dir'],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout.strip()
    return str(Path(out).parent)


def docker_rows() -> list[dict[str, str]] | None:
    """Running throwaway-project containers, or None if docker is unavailable."""
    fmt = '{{.Id}}\t{{.Name}}\t{{index .Config.Labels "com.docker.compose.project"}}\t{{.State.StartedAt}}'
    try:
        ids = subprocess.run(
            ['docker', 'ps', '-q'],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        ).stdout.split()
        if not ids:
            return []
        out = subprocess.run(
            ['docker', 'inspect', '--format', fmt, *ids],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    rows = []
    for line in out.splitlines():
        parts = line.split('\t')
        if len(parts) == 4:
            rows.append(dict(zip(('id', 'name', 'project', 'started'), parts, strict=True)))
    return rows


def containers_to_report(
    rows: list[dict[str, str]],
    all_cmdlines: str,
    now: datetime,
    max_age_s: float,
    orphan_age_s: float,
) -> list[Container]:
    """Throwaway-project containers older than max-age, or with no owning host process."""
    found: list[Container] = []
    for row in rows:
        project = row['project']
        if not THROWAWAY_PROJECT_RE.match(project):
            continue
        started = datetime.fromisoformat(
            row['started'].replace('Z', '+00:00').split('.')[0] + '+00:00'
        )
        age = (now - started).total_seconds()
        reasons = []
        if age > max_age_s:
            reasons.append(f'older than max-age ({int(max_age_s)}s)')
        if project not in all_cmdlines and age > orphan_age_s:
            reasons.append('no host process mentions this compose project')
        if reasons:
            found.append(Container(row['id'][:12], row['name'].lstrip('/'), project, age, reasons))
    return found


def fmt_age(seconds: float) -> str:
    """Compact human age: 3d4h, 5h12m, 7m, 40s."""
    s = int(seconds)
    if s >= 86400:
        return f'{s // 86400}d{s % 86400 // 3600}h'
    if s >= 3600:
        return f'{s // 3600}h{s % 3600 // 60}m'
    return f'{s // 60}m' if s >= 60 else f'{s}s'


def render(procs: list[Proc], boxes: list[Container], docker_ok: bool) -> str:
    """Human report plus the suggested SIGTERM command."""
    lines: list[str] = []
    for p in procs:
        lines.append(
            f'PID {p.pid} PPID {p.ppid} age {fmt_age(p.age_s)} cpu {p.cpu_pct}% rss {p.rss_kib // 1024}MiB'
        )
        lines.append(f'    cwd: {p.cwd or "?"}')
        lines.append(f'    cmd: {p.cmdline[:CMD_WIDTH]}')
        lines.extend(f'    why: {r}' for r in p.reasons)
    projects: dict[str, list[Container]] = {}
    for c in boxes:
        projects.setdefault(c.project, []).append(c)
    for project, members in projects.items():
        oldest = max(m.age_s for m in members)
        lines.append(
            f'COMPOSE PROJECT {project}: {len(members)} container(s), oldest up {fmt_age(oldest)}'
        )
        lines.extend(f'    why: {r}' for r in sorted({r for m in members for r in m.reasons}))
    if not docker_ok:
        lines.append('note: docker unavailable; containers not checked')
    if procs:
        lines.append(
            f'suggested (SIGTERM, a human runs it): kill {" ".join(str(p.pid) for p in procs)}'
        )
    if boxes:
        lines.append(
            'suggested: ./opentr.sh fresh-destroy <name> for otfresh-*; '
            'docker compose -p <project> down for the others'
        )
    return '\n'.join(lines) if lines else 'orphan-check: clean'


def parse_args(argv: list[str]) -> argparse.Namespace:
    """CLI; argparse exits 2 on a usage error."""
    ap = argparse.ArgumentParser(prog='orphan-check', description=__doc__)
    ap.add_argument('--max-age', type=float, default=DEFAULT_MAX_AGE_S, help='seconds (rule c)')
    ap.add_argument(
        '--orphan-age', type=float, default=DEFAULT_ORPHAN_AGE_S, help='seconds (rule b)'
    )
    ap.add_argument('--json', action='store_true', help='machine-readable output')
    ap.add_argument('--no-docker', action='store_true', help='skip the container check')
    ap.add_argument('--proc-root', default='/proc', help=argparse.SUPPRESS)
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Entry: 0 clean, 1 orphans found, 2 usage error (argparse)."""
    args = parse_args(sys.argv[1:] if argv is None else argv)
    proc_root = Path(args.proc_root)
    repo_root = main_repo_root()
    procs = scan(
        proc_root,
        repo_root,
        live_worktree_paths(repo_root),
        os.getuid(),
        own_ancestry(proc_root, os.getpid()),
        args.max_age,
        args.orphan_age,
        os.sysconf('SC_CLK_TCK'),
        os.sysconf('SC_PAGE_SIZE') // 1024,
    )
    rows = None if args.no_docker else docker_rows()
    boxes: list[Container] = []
    if rows is not None:
        cmdlines = ' '.join(
            _read(d / 'cmdline').replace('\0', ' ') for d in proc_root.iterdir() if d.name.isdigit()
        )
        boxes = containers_to_report(
            rows, cmdlines, datetime.now(UTC), args.max_age, args.orphan_age
        )
    docker_ok = args.no_docker or rows is not None
    if args.json:
        print(
            json.dumps(
                {
                    'processes': [asdict(p) for p in procs],
                    'containers': [asdict(c) for c in boxes],
                    'docker_checked': docker_ok,
                    'time': time.time(),
                },
                indent=2,
            )
        )
    else:
        print(render(procs, boxes, docker_ok))
    return 1 if procs or boxes else 0


if __name__ == '__main__':
    sys.exit(main())
