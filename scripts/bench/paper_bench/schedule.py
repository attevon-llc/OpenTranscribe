"""Seeded pass orders and the window plan (plan sections 5.3 and 11.0.4).

An order is a permutation of the recording ids drawn from ``SeededRandom(seed)``; the seed of a pass
is derived from the schedule seed, the window, the system and the pass index by a hash, so one
schedule seed reproduces every order and two passes never share a draw by accident.
"""

from __future__ import annotations

import hashlib
import random
from collections.abc import Sequence
from dataclasses import dataclass


class SeededRandom(random.Random):
    """Seeded generator for reproducible fixtures; never used for secrets."""


#: 8192 MiB minus the 380 MiB the driver reserves on GPU 1 (plan 5.6; a real 8 GB card differs).
EMULATED_8G_MB = 7812


@dataclass(frozen=True, slots=True)
class Session:
    """One stack bring-up of a window and what it measures.

    ``kind`` picks the runner: ``timing`` (passes over the window's set at each concurrency level),
    ``tool`` (an engine load tool: live, load, playback), ``coldstart`` or ``component``.
    """

    kind: str
    system: str
    #: Result directory of the session's run files (empty: ``T-<system>``).
    leg: str = ''
    #: Concurrency levels; one warm-up pass runs at the first, ``Window.timed`` timed passes at each.
    levels: tuple[int, ...] = (1,)
    #: VRAM budget emulated on the card, MiB (``None``: the profile's own budget).
    cap_mb: int | None = None
    #: Forced-alignment languages switched on for the session.
    align: tuple[str, ...] = ()
    #: Minutes budgeted for a session whose length is not a function of the audio.
    budget_min: float | None = None
    #: A shared-lock leg (host rules of a shared job, declared in ``overlap.owner``), not a window.
    shared: bool = False


@dataclass(frozen=True, slots=True)
class Window:
    """An exclusive one-hour window: its timing set, passes per level and its sessions in order."""

    id: str
    title: str
    set_name: str
    timed: int
    sessions: tuple[Session, ...]


T3, T8 = 'paper_timing_t3', 'paper_timing_t8'
#: The 13 windows of owner decision O-3. W1 and W2 are the pre-registered pair (T3); the others are
#: the full programme (plan 11.2): descriptive figure slots (W3-W6), T8 ABBA (W7, W8), concurrency
#: (W9-W11), memory cap (W12), cold start and components (W6 and W13).
WINDOWS: dict[str, Window] = {
    'W1': Window(
        'W1',
        'T3: C, B, A',
        T3,
        2,
        (Session('timing', 'C'), Session('timing', 'B'), Session('timing', 'A')),
    ),
    'W2': Window(
        'W2',
        'T3: B-fp16, B, C',
        T3,
        2,
        (Session('timing', 'B-fp16'), Session('timing', 'B'), Session('timing', 'C')),
    ),
    'W3': Window(
        'W3',
        'live first-word latency on C',
        T3,
        1,
        (Session('tool', 'C', 'L-live', budget_min=25),),
    ),
    'W4': Window(
        'W4',
        'stepped live load with a batch background on C',
        T3,
        1,
        (Session('tool', 'C', 'L-load', budget_min=35),),
    ),
    'W5': Window(
        'W5',
        'playback transcode beside a transcription on C',
        T3,
        1,
        (Session('tool', 'C', 'L-playback', budget_min=25),),
    ),
    'W6': Window(
        'W6',
        'alignment cost on C, then cold start of C',
        T3,
        1,
        (Session('timing', 'C', align=('en',)), Session('coldstart', 'C', 'K-C', budget_min=25)),
    ),
    'W7': Window(
        'W7', 'T8 ABBA, first half: C, B', T8, 1, (Session('timing', 'C'), Session('timing', 'B'))
    ),
    'W8': Window(
        'W8', 'T8 ABBA, second half: B, C', T8, 1, (Session('timing', 'B'), Session('timing', 'C'))
    ),
    'W9': Window(
        'W9',
        'T8 at concurrency 4 and 8 on A',
        T8,
        1,
        (Session('timing', 'A', 'C-A', levels=(4, 8)),),
    ),
    'W10': Window(
        'W10',
        'T8 at concurrency 4 and 8 on B',
        T8,
        1,
        (Session('timing', 'B', 'C-B', levels=(4, 8)),),
    ),
    'W11': Window(
        'W11',
        'T8 at concurrency 4 and 8 on C',
        T8,
        1,
        (Session('timing', 'C', 'C-C', levels=(4, 8)),),
    ),
    'W12': Window(
        'W12',
        'T8 solo and at 4: 12 GB then 8 GB emulated on C',
        T8,
        1,
        (
            Session('timing', 'C', 'M-2-12g', levels=(1, 4)),
            Session('timing', 'C', 'M-2-8g', levels=(1, 4), cap_mb=EMULATED_8G_MB),
        ),
    ),
    'W13': Window(
        'W13',
        'cold start of B, then component benchmarks',
        T3,
        1,
        (
            Session('coldstart', 'B', 'K-B', budget_min=15),
            Session('component', 'C', 'U', budget_min=25),
        ),
    ),
}
#: Shared-lock legs outside the 13 windows (plan 11.2): the 8 GB correctness check and the CUDA
#: determinism check. ``(window whose set and seed they use, session)``.
EXTRA_LEGS: dict[str, tuple[str, Session]] = {
    'M-1': (
        'W12',
        Session('timing', 'C', 'M-1', levels=(1, 4), cap_mb=EMULATED_8G_MB, shared=True),
    ),
    'B-1': ('W13', Session('component', 'C', 'B-1', shared=True, budget_min=15)),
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
    SeededRandom(seed).shuffle(order)
    return order


@dataclass(frozen=True, slots=True)
class PassPlan:
    """One pass of a session: its kind, seed, the order it runs in and its concurrency."""

    window: str
    system: str
    index: int
    kind: str
    seed: int
    order: tuple[str, ...]
    concurrency: int = 1


def session_passes(
    window: str,
    system: str,
    recordings: Sequence[str],
    *,
    schedule_seed: int = DEFAULT_SEED,
    timed: int = TIMED_PASSES,
    levels: Sequence[int] = (1,),
) -> list[PassPlan]:
    """One untimed warm-up at the first level, then ``timed`` timed passes at each level."""
    kinds = [('warmup', levels[0])] + [('timed', level) for level in levels for _ in range(timed)]
    plans = []
    for index, (kind, level) in enumerate(kinds):
        seed = pass_seed(schedule_seed, window, system, index)
        order = tuple(pass_order(recordings, seed))
        plans.append(PassPlan(window, system, index, kind, seed, order, level))
    return plans


def estimate_session_minutes(
    session: Session, total_audio_s: float, n_files: int, *, timed: int = TIMED_PASSES
) -> float:
    """Planned minutes of one session: stack overhead plus its passes at the budget RTF.

    Passes are one warm-up plus ``timed`` per concurrency level (concurrency is budgeted at the solo
    rate, an upper bound). A session that is not a function of the audio states its own budget.
    """
    if session.budget_min is not None:
        return SESSION_OVERHEAD_MIN + session.budget_min
    passes = 1 + timed * len(session.levels)
    pass_s = total_audio_s * BUDGET_RTF[session.system] + n_files * (
        PER_FILE_OVERHEAD_S + COOLDOWN_S
    )
    return SESSION_OVERHEAD_MIN + passes * pass_s / 60


def window_plan(
    window: str, total_audio_s: float, n_files: int, *, timed: int | None = None
) -> list[tuple[Session, float]]:
    """``[(session, estimated minutes)]`` of a window's sessions, in order."""
    win = WINDOWS[window]
    return [
        (
            s,
            estimate_session_minutes(
                s, total_audio_s, n_files, timed=win.timed if timed is None else timed
            ),
        )
        for s in win.sessions
    ]


def session_for(window: str, system: str) -> Session:
    """The window's session of ``system`` (or a plain timing session when it has none)."""
    for session in WINDOWS[window].sessions:
        if session.kind == 'timing' and session.system == system:
            return session
    return Session('timing', system)


def session_fits(minutes_left: float, estimate_min: float) -> bool:
    """A session starts only when its estimate fits in the time left of the booked window."""
    return estimate_min <= minutes_left
