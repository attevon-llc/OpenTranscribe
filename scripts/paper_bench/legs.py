"""Every leg the driver can run, by id: one registry for the command line and the contract test."""

from __future__ import annotations

from collections.abc import Callable

from paper_bench import run
from paper_bench.systems import ACCURACY_LEGS, TIMING_LEGS

#: Window a timing leg is seeded with when none is named (the seed only fixes the pass orders).
DEFAULT_WINDOW = 'W1'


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
