"""Every leg and window session the driver can run, by id: one registry for the CLI and the tests."""

from __future__ import annotations

from collections.abc import Callable

from paper_bench import run, schedule, tool_legs
from paper_bench.systems import ACCURACY_LEGS, TIMING_LEGS

#: Window a timing leg is seeded with when none is named (the seed only fixes the pass orders).
DEFAULT_WINDOW = 'W1'

#: Runner of each session kind that is not a timing session; filled by the modules that own them.
SESSION_RUNNERS: dict[
    str, Callable[[str, schedule.Session, run.Options, Callable[[str], None]], int]
] = {
    'tool': tool_legs.tool_session,
}


def run_session(
    window: str,
    session: schedule.Session,
    opts: run.Options,
    out: Callable[[str], None] = print,
) -> int:
    """Run one session of a window by its kind."""
    if session.kind == 'timing':
        return run.timing_session(window, session, opts, out)
    runner = SESSION_RUNNERS.get(session.kind)
    if runner is None:
        out(f'no runner for session kind {session.kind!r} yet')
        return 2
    return runner(window, session, opts, out)


def window_sessions() -> list[tuple[str, schedule.Session]]:
    """Every ``(window, session)`` of the 13 windows."""
    return [(w, s) for w, win in schedule.WINDOWS.items() for s in win.sessions]


def dry_run_legs() -> list[str]:
    """Ids of every leg that can be listed without a stack."""
    return [*ACCURACY_LEGS, *TIMING_LEGS]


def dispatch(
    leg_id: str,
    opts: run.Options,
    out: Callable[[str], None] = print,
    window: str | None = None,
) -> int:
    """Run one leg by id; an unknown id exits 2."""
    if leg_id in ACCURACY_LEGS:
        return run.accuracy_leg(leg_id, opts, out)
    if leg_id in TIMING_LEGS:
        return run.timing_session(window or DEFAULT_WINDOW, TIMING_LEGS[leg_id], opts, out)
    return 2
