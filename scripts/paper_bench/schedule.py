"""Seeded pass orders and the window plan (plan sections 5.3 and 11.0.4).

An order is a permutation of the recording ids drawn from ``random.Random(seed)``; the seed of a pass
is derived from the schedule seed, the window, the system and the pass index by a hash, so one
schedule seed reproduces every order and two passes never share a draw by accident.
"""

from __future__ import annotations

import hashlib
import random
from collections.abc import Sequence
from dataclasses import dataclass

# Sessions of each window in order: the reverse order in W2 keeps slow host drift from lining up
# with one system (docs/design/v080_research_benchmark_plan.md 11.0.4).
WINDOWS: dict[str, tuple[str, ...]] = {
    'W1': ('C', 'B', 'A'),
    'W2': ('B-fp16', 'B', 'C'),
}
DEFAULT_SEED = 20261206
TIMED_PASSES = 2
COOLDOWN_S = 5
#: Minutes a session needs beyond its passes: stack up and down (11.0.4 budgets ~7).
SESSION_OVERHEAD_MIN = 7
#: Solo real-time factors (wall / audio) the window plan budgets with; the plan's own estimates.
#: C-pk is budgeted like C: Parakeet is not measured yet, and an over-estimate only costs slack.
BUDGET_RTF = {'C': 0.015, 'C-pk': 0.015, 'B': 0.025, 'B-fp16': 0.025, 'A': 0.04}
PER_FILE_OVERHEAD_S = 15


def pass_seed(schedule_seed: int, window: str, system: str, index: int) -> int:
    """Seed of one pass, derived by hash so every pass has its own draw."""
    digest = hashlib.sha256(f'{schedule_seed}|{window}|{system}|{index}'.encode()).digest()
    return int.from_bytes(digest[:4], 'big')


def pass_order(recordings: Sequence[str], seed: int) -> list[str]:
    """A reproducible permutation of ``recordings`` for ``seed``."""
    order = sorted(recordings)
    random.Random(seed).shuffle(order)
    return order


@dataclass(frozen=True, slots=True)
class PassPlan:
    """One pass of a session: its kind, seed and the order it runs in."""

    window: str
    system: str
    index: int
    kind: str
    seed: int
    order: tuple[str, ...]


def session_passes(
    window: str,
    system: str,
    recordings: Sequence[str],
    *,
    schedule_seed: int = DEFAULT_SEED,
    timed: int = TIMED_PASSES,
) -> list[PassPlan]:
    """One untimed warm-up pass followed by ``timed`` timed passes, each with its own order."""
    kinds = ['warmup'] + ['timed'] * timed
    plans = []
    for index, kind in enumerate(kinds):
        seed = pass_seed(schedule_seed, window, system, index)
        plans.append(
            PassPlan(window, system, index, kind, seed, tuple(pass_order(recordings, seed)))
        )
    return plans


def estimate_session_minutes(
    system: str, total_audio_s: float, n_files: int, *, timed: int = TIMED_PASSES
) -> float:
    """Planned minutes of one session: stack overhead plus (1 + timed) passes at the budget RTF."""
    pass_s = total_audio_s * BUDGET_RTF[system] + n_files * (PER_FILE_OVERHEAD_S + COOLDOWN_S)
    return SESSION_OVERHEAD_MIN + (1 + timed) * pass_s / 60


def window_plan(
    window: str, total_audio_s: float, n_files: int, *, timed: int = TIMED_PASSES
) -> list[tuple[str, float]]:
    """``[(system, estimated minutes)]`` of a window's sessions, in order."""
    return [
        (system, estimate_session_minutes(system, total_audio_s, n_files, timed=timed))
        for system in WINDOWS[window]
    ]


def session_fits(minutes_left: float, estimate_min: float) -> bool:
    """A session starts only when its estimate fits in the time left of the booked window."""
    return estimate_min <= minutes_left
