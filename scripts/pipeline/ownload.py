"""The CPU load the pipeline's own legs cause, so a load gate can tell it from foreign load.

``/proc/loadavg`` counts every runnable (R) and uninterruptible (D) task on the host. The browser
gate of the scheduler wants to know whether OTHER people's work is loading the host; our own pinned
stage-1 legs (51-95 load on 48 cores at the start of a run) are not a reason to hold the release
test. Each leg runs in its own session (``runner.run_leg`` uses ``start_new_session``), so the
tasks of a leg are the tasks whose session id is the pid of one of our children. Stacks started
through the docker daemon are not in those sessions and so still count as foreign: the gate errs
on the side of holding.

Docs: ``proc(5)`` (``/proc/<pid>/stat`` fields 3 state, 4 ppid, 6 session; ``/proc/<pid>/task``).
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

PROC = Path('/proc')
#: Task states that ``/proc/loadavg`` counts: running and uninterruptible sleep.
LOAD_STATES = frozenset('RD')


def _stat_fields(path: Path) -> tuple[str, int, int] | None:
    """``(state, ppid, session)`` of one ``/proc/.../stat``, or None when the task is gone."""
    try:
        text = path.read_text(encoding='ascii', errors='replace')
    except OSError:
        return None
    # The command name is in parentheses and may hold spaces or parentheses: split after the last.
    rest = text.rpartition(')')[2].split()
    try:
        return rest[0], int(rest[1]), int(rest[3])
    except (IndexError, ValueError):
        return None


def _pids() -> Iterator[int]:
    try:
        entries = list(PROC.iterdir())
    except OSError:
        return
    for entry in entries:
        if entry.name.isdigit():
            yield int(entry.name)


def child_sessions(parent_pid: int) -> set[int]:
    """The sessions led by direct children of ``parent_pid``: one per leg it started."""
    found: set[int] = set()
    for pid in _pids():
        fields = _stat_fields(PROC / str(pid) / 'stat')
        if fields and fields[1] == parent_pid and fields[2] == pid:
            found.add(pid)
    return found


def runnable_in_sessions(sessions: set[int]) -> int:
    """Tasks (threads) in state R or D whose session is in ``sessions``."""
    if not sessions:
        return 0
    count = 0
    for pid in _pids():
        head = _stat_fields(PROC / str(pid) / 'stat')
        if head is None or head[2] not in sessions:
            continue
        try:
            tasks = list((PROC / str(pid) / 'task').iterdir())
        except OSError:
            continue
        for tid in tasks:
            task = _stat_fields(tid / 'stat')
            if task and task[0] in LOAD_STATES:
                count += 1
    return count


def own_load() -> float:
    """The runnable tasks of the legs this process started, as the same unit ``load1`` counts."""
    return float(runnable_in_sessions(child_sessions(os.getpid())))
