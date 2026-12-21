"""Run the legs as a DAG under a resource pool: CPU tracks, GPU slots, singletons, a load gate.

The order comes from ``graphlib.TopologicalSorter`` used the documented parallel way
(``prepare``, ``get_ready``, ``done``; docs.python.org/3/library/graphlib.html). Ready legs start
wide and browser legs first and then critical-path-first (the longest chain of expected times
behind a leg, itself included), as soon as their resources are free; each runs as a task of one
``asyncio.TaskGroup`` (docs.python.org/3/library/asyncio-task.html#task-groups), so an
interrupt or a harness error stops every running leg. A leg runs once: a red is never retried.

Host sharing follows the host-coordination protocol: a browser leg waits until the 1-minute
load that our own legs do not cause is under ``max_load`` and writes a ``NO-OVERLAP`` line while it
runs; legs heavier than 8 cores are held while a browser leg runs, and a browser leg long enough to
outlast that wait does not overtake a ready one; heavy legs wait while another project's
``NO-OVERLAP`` line is present. Every wait is bounded and ends in a BLOCKED verdict, never a hang.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import datetime as dt
import fcntl
import graphlib
import heapq
import os
import re
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, override

from . import ownload, runner
from .model import GREEN, SHARD_COUNTS, Leg, Table, Track, Verdict, open_tracks

#: A leg above this many cores is held while a browser phase runs.
BROWSER_CPU_CAP = 8
#: How long a gate may hold a ready leg before it is BLOCKED.
GATE_MAX_WAIT_S = 1800.0
#: A leg above this many cores (or holding a GPU) waits while another project posts NO-OVERLAP.
LIGHT_CPU = 4
#: The protocol's longest NO-OVERLAP window.
NO_OVERLAP_MAX = dt.timedelta(minutes=90)
#: The first port block of a sharded leg (``ports:test-1``); shard i holds ``ports:test-i``.
_FIRST_BLOCK = re.compile(r'(ports:[a-z0-9-]+-)1')
#: GPU slot kinds, as scripts/lib/gpu_slots.py names them: the card's own engine profile, or the
#: lazy profile a shard stack runs beside the card's own slots.
OWN = 'own'
LAZY = 'lazy'


@dataclass(frozen=True)
class Grant:
    """The resources one running leg holds."""

    track: Track | None
    cores: tuple[int, ...]
    #: One entry per granted slot, so a card that gives two slots appears twice.
    cards: tuple[str, ...]
    singletons: tuple[str, ...]
    #: The shard count of a ``gpu:shards`` leg (its slot count), else 0.
    shards: int = 0
    #: Each granted slot's kind, as ``cards``: ``own`` (the card's own engine profile) or
    #: ``lazy`` (the lazy profile, scripts/lib/gpu_slots.py header). Empty when no card.
    kinds: tuple[str, ...] = ()

    def describe(self) -> str:
        """``cpu:C/4 gpu:1 stock`` style text for the timeline."""
        parts = [f'cpu:{self.track.name}/{len(self.cores)}'] if self.track else []
        parts += [f'gpu:{c}' for c in self.cards]
        return ' '.join([*parts, *self.singletons])

    @property
    def pinned_cores(self) -> tuple[int, ...] | None:
        """The cores to pass to ``taskset``, or None on an unpinned track."""
        return self.cores if self.track and self.track.pin else None


class ResourcePool:
    """Counts what is free: cores per track, GPU slots per card, held singletons.

    ``uuids`` (card -> GPU UUID) and ``env`` (what every leg is given about the GPUs) come from
    the GPU slot adapter of ``cli.py``; the pool hands them to :func:`runner.leg_env`.

    ``lazy_slots`` (card -> count) says how many of a card's slots are lazy: a stack there runs the
    lazy engine profile, which only the shard stacks of ``gpu:shards`` start, so every other leg
    takes an own slot. A ``gpu:card+1`` or ``gpu:card`` leg holds the whole card, its lazy slots
    included.
    """

    def __init__(
        self,
        tracks: dict[str, Track],
        gpu_slots: dict[str, int],
        *,
        lazy_slots: dict[str, int] | None = None,
        uuids: dict[str, str] | None = None,
        env: dict[str, str] | None = None,
    ) -> None:
        """Start with every core free and ``gpu_slots`` (card -> slots, lazy ones included) free."""
        self._tracks = tracks
        self._free_cores = {name: list(t.cores) for name, t in tracks.items()}
        self._gpu_free = dict(gpu_slots)
        self._gpu_total = dict(gpu_slots)
        lazy = lazy_slots or {}
        self._lazy_total = {card: min(lazy.get(card, 0), n) for card, n in gpu_slots.items()}
        self._lazy_free = dict(self._lazy_total)
        self._held: set[str] = set()
        self.uuids = dict(uuids or {})
        self.env = dict(env or {})

    @property
    def gpu_total(self) -> dict[str, int]:
        """Slots per booked card, lazy ones included."""
        return dict(self._gpu_total)

    @property
    def lazy_total(self) -> dict[str, int]:
        """Lazy slots per booked card."""
        return dict(self._lazy_total)

    def _own_free(self, card: str) -> int:
        return self._gpu_free[card] - self._lazy_free[card]

    def slots_for(self, leg: Leg) -> int:
        """The slots the leg takes: its ``gpu:N``, or for ``gpu:shards`` 4, 2 or 1 by the pool."""
        if leg.whole_card:
            return 1 + max(self._gpu_total.values(), default=0)
        if leg.one_card:
            return min((n for n in self._gpu_total.values() if n > 0), default=1)
        if not leg.sharded:
            return leg.gpu_slots
        total = sum(self._gpu_total.values())
        return next((k for k in SHARD_COUNTS if k <= total), min(SHARD_COUNTS))

    def singletons_for(self, leg: Leg) -> tuple[str, ...]:
        """The leg's singletons; a sharded leg's ``ports:<x>-1`` becomes ``<x>-1`` .. ``<x>-N``."""
        if not leg.sharded:
            return leg.singletons
        out: list[str] = []
        for res in leg.singletons:
            first = _FIRST_BLOCK.fullmatch(res)
            if first:
                out += [f'{first.group(1)}{i}' for i in range(1, self.slots_for(leg) + 1)]
            else:
                out.append(res)
        return tuple(out)

    def never_fits(self, leg: Leg) -> str | None:
        """Why the leg could not start even on an idle pool, or None."""
        total = sum(self._gpu_total.values())
        cards = sum(1 for n in self._gpu_total.values() if n > 0)
        if leg.whole_card:
            if cards < 2:
                return (
                    f'needs a whole GPU card plus one slot on another card; {cards} card(s) booked'
                )
            return None
        if leg.one_card:
            return None if cards else f'needs a whole GPU card; {cards} card(s) booked'
        need = self.slots_for(leg)
        if not leg.sharded and need > max(cards, 1):
            return f'needs {need} distinct GPU card(s); {cards} card(s) booked'
        own_cards = sum(1 for c, n in self._gpu_total.items() if n > self._lazy_total[c])
        if not leg.sharded and need > own_cards:
            return f'needs an own slot on {need} distinct GPU card(s); {own_cards} card(s) have one'
        if need > total:
            return f'needs {need} GPU slot(s); {total} slot(s) booked'
        return None

    def _pick_cards(self, leg: Leg, count: int) -> tuple[tuple[str, str], ...] | None:
        """``count`` free ``(card, kind)`` slots, from the cards with the most free slots first.

        ``gpu:shards`` may take several slots of one card (each shard is its own stack), own slots
        first and the lazy ones last; ``gpu:N`` takes one own slot on each of N distinct cards,
        because it tests N cards, not N slots. None when they are not free.
        """
        own = sorted(
            ((c, self._own_free(c)) for c in self._gpu_free), key=lambda cn: (-cn[1], cn[0])
        )
        if leg.sharded:
            slots = [(card, OWN) for card, n in own for _ in range(n)]
            lazy = sorted(self._lazy_free.items(), key=lambda cn: (-cn[1], cn[0]))
            slots += [(card, LAZY) for card, n in lazy for _ in range(n)]
        else:
            slots = [(card, OWN) for card, n in own if n > 0]
        return tuple(slots[:count]) if len(slots) >= count else None

    def _pick_whole_card(self) -> tuple[tuple[str, str], ...] | None:
        """One own slot of a card, then every slot of another card that is wholly free, or None.

        The whole card is the one with the most slots (the larger card), and the single slot
        comes first, so ``OT_PIPELINE_GPU_CARDS`` reads ``<engine card> <whole card>``.
        """
        whole = sorted(
            (c for c, n in self._gpu_free.items() if n > 0 and n == self._gpu_total[c]),
            key=lambda c: (-self._gpu_total[c], c),
        )
        for card in whole:
            others = sorted(
                (c for c in self._gpu_free if c != card and self._own_free(c) > 0),
                key=lambda c: (-self._own_free(c), c),
            )
            if others:
                lazy = self._lazy_total[card]
                kinds = [OWN] * (self._gpu_total[card] - lazy) + [LAZY] * lazy
                return ((others[0], OWN), *((card, kind) for kind in kinds))
        return None

    def _pick_one_card(self) -> tuple[tuple[str, str], ...] | None:
        """Every slot of one wholly free card, the one with the fewest slots first, or None.

        The smallest card blocks the fewest other legs while the leg holds it.
        """
        free = sorted(
            (c for c, n in self._gpu_free.items() if n > 0 and n == self._gpu_total[c]),
            key=lambda c: (self._gpu_total[c], c),
        )
        if not free:
            return None
        card = free[0]
        lazy = self._lazy_total[card]
        return tuple(
            (card, kind) for kind in [OWN] * (self._gpu_total[card] - lazy) + [LAZY] * lazy
        )

    def try_acquire(self, leg: Leg) -> Grant | None:
        """Take the leg's resources if all are free now; otherwise take nothing."""
        singletons = self.singletons_for(leg)
        if any(s in self._held for s in singletons):
            return None
        need = self.slots_for(leg)
        if leg.whole_card:
            taken = self._pick_whole_card()
        elif leg.one_card:
            taken = self._pick_one_card()
        else:
            taken = self._pick_cards(leg, need) if need else ()
        if taken is None:
            return None
        candidates = [leg.track] if leg.track else open_tracks(self._tracks)
        fitting = [t for t in candidates if t and len(self._free_cores[t]) >= leg.cpu]
        if not fitting:
            return None
        # Best fit: the track with the fewest free cores that still holds the leg.
        name = min(fitting, key=lambda t: len(self._free_cores[t]))
        cores = tuple(self._free_cores[name][: leg.cpu])
        del self._free_cores[name][: leg.cpu]
        for card, kind in taken:
            self._gpu_free[card] -= 1
            if kind == LAZY:
                self._lazy_free[card] -= 1
        self._held.update(singletons)
        shards = len(taken) if leg.sharded else 0
        cards = tuple(card for card, _ in taken)
        kinds = tuple(kind for _, kind in taken)
        return Grant(self._tracks[name], cores, cards, singletons, shards, kinds)

    def release(self, grant: Grant) -> None:
        """Give a finished leg's resources back."""
        if grant.track:
            self._free_cores[grant.track.name].extend(grant.cores)
            self._free_cores[grant.track.name].sort()
        for card, kind in zip(grant.cards, grant.kinds or (OWN,) * len(grant.cards), strict=True):
            self._gpu_free[card] += 1
            if kind == LAZY:
                self._lazy_free[card] += 1
        self._held.difference_update(grant.singletons)


class ResultStore(Protocol):
    """Where verdicts of identical inputs are looked up and recorded (the result cache)."""

    def key(self, leg: Leg, command: str) -> str | None:
        """The leg's content key, or None when it has none (dirty tree, uncached leg)."""

    def lookup(self, key: str) -> str | None:
        """The run dir of an earlier PASS with this key, or None."""

    def record(self, key: str, result: runner.LegResult) -> None:
        """Store a PASS under ``key``."""


class NoStore(ResultStore):
    """No result reuse: every leg runs."""

    @override
    def key(self, leg: Leg, command: str) -> str | None:
        """Never a key."""
        return None

    @override
    def lookup(self, key: str) -> str | None:
        """Never a hit."""
        return None

    @override
    def record(self, key: str, result: runner.LegResult) -> None:
        """Nothing is stored."""


class HostCoord:
    """The host-coordination files: the shared heavy lock and the ``overlap.owner`` lines."""

    def __init__(self, root: Path | None, project: str = 'OT') -> None:
        """Use ``root`` when it is a directory; otherwise every method is a no-op."""
        self.root = root if root and root.is_dir() else None
        self.project = project

    def _owner(self) -> Path | None:
        return self.root / 'overlap.owner' if self.root else None

    def lines(self) -> list[str]:
        """Every line of ``overlap.owner``."""
        owner = self._owner()
        if owner is None or not owner.exists():
            return []
        return owner.read_text(encoding='utf-8').splitlines()

    def foreign_no_overlap(self) -> list[str]:
        """Other projects' ``NO-OVERLAP`` lines."""
        mine = f'NO-OVERLAP {self.project} '
        return [
            ln for ln in self.lines() if ln.startswith('NO-OVERLAP') and not ln.startswith(mine)
        ]

    def add(self, line: str) -> None:
        """Append a line to ``overlap.owner``."""
        owner = self._owner()
        if owner is not None:
            runner.append_line(owner, line)

    def remove(self, line: str) -> None:
        """Remove exactly this line (atomic rewrite)."""
        owner = self._owner()
        if owner is None:
            return
        kept = [ln for ln in self.lines() if ln != line]
        tmp = owner.with_name(f'.{owner.name}.{os.getpid()}')
        tmp.write_text(''.join(f'{ln}\n' for ln in kept), encoding='utf-8')
        tmp.replace(owner)

    @contextlib.contextmanager
    def shared_lock(self, wait_s: float, poll_s: float = 5.0) -> Iterator[None]:
        """Hold ``heavy.lock`` shared (``flock -s``), waiting at most ``wait_s`` for it."""
        with self._heavy_lock(fcntl.LOCK_SH, wait_s, poll_s):
            yield

    @contextlib.contextmanager
    def exclusive_lock(self, wait_s: float, poll_s: float = 5.0) -> Iterator[None]:
        """Hold ``heavy.lock`` exclusively (``flock -x``), waiting at most ``wait_s`` for it."""
        with self._heavy_lock(fcntl.LOCK_EX, wait_s, poll_s):
            yield

    @contextlib.contextmanager
    def _heavy_lock(self, mode: int, wait_s: float, poll_s: float) -> Iterator[None]:
        if self.root is None:
            yield
            return
        with (self.root / 'heavy.lock').open('a') as fh:
            deadline = time.monotonic() + wait_s
            while True:
                try:
                    fcntl.flock(fh, mode | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f'heavy.lock not free for {wait_s:.0f} s') from None
                    time.sleep(poll_s)
            try:
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)


@dataclass
class RunContext:
    """Where a run writes and what it expands commands with."""

    out: Path
    values: dict[str, str]
    env: dict[str, str]
    commit: str
    clean: bool
    grace_s: float = 120.0
    max_load: float = 40.0
    gate_poll_s: float = 15.0
    gate_max_wait_s: float = GATE_MAX_WAIT_S
    load1: Callable[[], float] = field(default=lambda: os.getloadavg()[0])
    #: Runnable tasks our own legs cause; the browser gate subtracts them from ``load1``.
    own_load: Callable[[], float] = field(default=ownload.own_load)
    #: Why the checkout no longer is the pinned clean commit, or None (prep and round only).
    checkout: Callable[[], str | None] | None = None
    #: One id for every leg of this run (OT_PIPELINE_RUN_ID): fresh-stack-lib.sh treats gate
    #: processes and stacks that carry it as siblings, not competitors.
    run_id: str = field(default_factory=lambda: f'otp-{uuid.uuid4().hex[:16]}')


def critical_paths(table: Table, ids: list[str]) -> dict[str, int]:
    """Per selected leg, the longest chain of ``expected_s`` that starts at it.

    The chain runs through the legs that wait for it (their deps and ``after``), itself included.
    """
    selected = set(ids)
    waiters: dict[str, list[str]] = {i: [] for i in ids}
    for leg_id in ids:
        for dep in table.legs[leg_id].order_deps:
            if dep in selected:
                waiters[dep].append(leg_id)
    sorter = graphlib.TopologicalSorter(
        {i: [d for d in table.legs[i].order_deps if d in selected] for i in ids}
    )
    path: dict[str, int] = {}
    # static_order lists dependencies first, so reversed visits every waiter before its dependency.
    for leg_id in reversed(list(sorter.static_order())):
        behind = max((path[w] for w in waiters[leg_id]), default=0)
        path[leg_id] = table.legs[leg_id].expected_s + behind
    return path


def start_order(legs: list[Leg], paths: dict[str, int]) -> list[Leg]:
    """Wide and browser legs first, and within each group the longest chain behind a leg first.

    A leg above :data:`BROWSER_CPU_CAP` cores goes ahead of the small ones so that none of them
    takes its cores; a browser leg keeps its rank against it (:func:`overtaken` decides which of
    the two starts). The longest chain decides the run's end. Stable, so file order breaks ties; a
    leg outside ``paths`` ranks by its own expected time.
    """
    return sorted(
        legs,
        key=lambda lg: (
            lg.cpu <= BROWSER_CPU_CAP and 'browser' not in lg.resources,
            -paths.get(lg.id, lg.expected_s),
        ),
    )


def overtaken(leg: Leg, unstarted: list[Leg], bound_s: float) -> Leg | None:
    """The ready wide leg that starting ``leg`` now could get BLOCKED, or None.

    A leg above :data:`BROWSER_CPU_CAP` cores does not start while a browser leg runs and is BLOCKED
    after ``bound_s``, so a browser leg whose timeout exceeds that bound starts after it.
    """
    if 'browser' not in leg.resources or leg.timeout_s <= bound_s:
        return None
    return next((lg for lg in unstarted if lg.cpu > BROWSER_CPU_CAP), None)


def _blocked_by_deps(leg: Leg, verdicts: dict[str, Verdict]) -> str | None:
    bad = [f'{d} {verdicts[d]}' for d in leg.deps if verdicts.get(d) not in GREEN]
    return f'dependency not green: {", ".join(bad)}' if bad else None


class Scheduler:
    """Runs a set of legs to their verdicts and writes the timeline as each one ends."""

    def __init__(
        self,
        table: Table,
        leg_ids: list[str],
        pool: ResourcePool,
        ctx: RunContext,
        *,
        coord: HostCoord | None = None,
        store: ResultStore | None = None,
    ) -> None:
        """Prepare to run ``leg_ids`` of ``table``; nothing starts before :meth:`run`."""
        self.table = table
        self.ids = leg_ids
        self.pool = pool
        self.ctx = ctx
        self.coord = coord or HostCoord(None)
        self.store: ResultStore = store or NoStore()
        self.results: dict[str, runner.LegResult] = {}
        self._running: dict[asyncio.Task[runner.LegResult], tuple[Leg, Grant, str]] = {}
        self._waiting_since: dict[str, float] = {}
        self._keys: dict[str, str] = {}
        self._changed = ''
        self._paths = critical_paths(table, leg_ids)
        self._sorter: graphlib.TopologicalSorter[str] = graphlib.TopologicalSorter(
            {i: [d for d in table.legs[i].order_deps if d in leg_ids] for i in leg_ids}
        )

    # -- recording ---------------------------------------------------------------------------
    def _finish(self, result: runner.LegResult) -> None:
        self.results[result.leg] = result
        runner.append_line(self.ctx.out / 'timeline.tsv', runner.timeline_row(result))
        runner.append_line(self.ctx.out / 'status.tsv', runner.status_row(result, self.ctx.commit))
        if result.verdict is Verdict.PASS and result.key:
            self.store.record(result.key, result)

    def _settle(self, leg: Leg, reason: str, verdict: Verdict = Verdict.NOT_RUN) -> None:
        now = runner.utcnow()
        self._finish(runner.LegResult(leg.id, verdict, now, now, None, reason))

    # -- admission ---------------------------------------------------------------------------
    def _finish_group(self, leg: Leg) -> None:
        """A group passes when every shard did; its row spans the shards' first start to last end."""
        shards = [self.results[d] for d in leg.deps if d in self.results]
        bad = [f'{r.leg} {r.verdict}' for r in shards if r.verdict not in GREEN]
        now = runner.utcnow()
        start = min((r.start for r in shards), default=now)
        end = max((r.end for r in shards), default=now)
        note = f'{len(bad)} of {len(shards)} shards not green: {", ".join(bad[:10])}' if bad else ''
        if not shards:
            # A group that checked nothing proves nothing (an empty hook list, a broken split).
            note = 'no shard ran'
        verdict = Verdict.FAIL if bad or not shards else Verdict.PASS
        self._finish(runner.LegResult(leg.id, verdict, start, end, None, note))

    def _decided_without_running(self, leg: Leg, key: str | None) -> bool:
        if leg.group and not self._changed:
            self._finish_group(leg)
            return True
        verdicts = {k: r.verdict for k, r in self.results.items()}
        reason = (
            (self._changed and f'not started: the checkout changed ({self._changed})')
            or _blocked_by_deps(leg, verdicts)
            or leg.pending
            or self.pool.never_fits(leg)
        )
        if reason:
            self._settle(leg, reason)
            return True
        reused = self.store.lookup(key) if key else None
        if key and reused:
            now = runner.utcnow()
            self._finish(
                runner.LegResult(leg.id, Verdict.REUSED, now, now, None, '', '', key, reused)
            )
            return True
        return False

    def _gate(self, leg: Leg, unstarted: list[Leg]) -> str | None:
        """Why a leg must wait although its resources may be free, or None.

        ``unstarted`` holds the other ready legs that have not started.
        """
        browser_running = any('browser' in lg.resources for lg, _, _ in self._running.values())
        if leg.cpu > BROWSER_CPU_CAP and browser_running:
            return f'held: a browser phase runs and the leg wants {leg.cpu} cores'
        heavy = leg.cpu > LIGHT_CPU or leg.gpu_slots or 'browser' in leg.resources
        foreign = self.coord.foreign_no_overlap() if heavy else []
        if foreign:
            return f'held: {foreign[0]}'
        if 'browser' in leg.resources:
            wide = overtaken(leg, unstarted, self.ctx.gate_max_wait_s)
            if wide:
                return f'held: {wide.id} wants {wide.cpu} cores and has not started'
            load = self.ctx.load1()
            own = min(self.ctx.own_load(), load)
            if load - own >= self.ctx.max_load:
                return (
                    f'load gate: 1-min load {load - own:.1f} >= {self.ctx.max_load:.0f} '
                    f'({load:.1f} in all, {own:.1f} from our own legs)'
                )
        return None

    def _proof_expected(self, leg: Leg, proof_leg: str) -> bool:
        """True when ``proof_leg`` passed, or is still to end and ``leg`` is not ordered after it.

        A leg that does not wait for its proof is handed the status file anyway: the leg's script
        waits at the step that needs the proof and runs the check itself when the row is not a PASS
        for this commit (60-test.sh). A proof leg outside this run never writes a row, so there is
        nothing to wait for and the leg runs its own check from the start.
        """
        done = self.results.get(proof_leg)
        if done is not None:
            return done.verdict is Verdict.PASS
        return proof_leg in self.ids and proof_leg not in leg.order_deps

    def _start(self, tg: asyncio.TaskGroup, leg: Leg, grant: Grant) -> None:
        env = runner.leg_env(
            dict(self.ctx.env, **self.pool.env),
            leg.id,
            self.ctx.out,
            self.ctx.run_id,
            grant.cards,
            self.pool.uuids,
            grant.shards,
            grant.kinds,
        )
        for var, proof_leg in leg.proof_env.items():
            if self.ctx.clean and self._proof_expected(leg, proof_leg):
                env[var] = str(self.ctx.out / 'status.tsv')
        line = ''
        if 'browser' in leg.resources:
            until = runner.utcnow() + min(dt.timedelta(seconds=leg.timeout_s), NO_OVERLAP_MAX)
            line = f'NO-OVERLAP {self.coord.project} {leg.id} until {until:%Y-%m-%dT%H:%M:%SZ}'
            self.coord.add(line)
        task = tg.create_task(
            runner.run_leg(
                leg,
                leg.expand(self.ctx.values),
                self.ctx.out / f'{leg.id}.log',
                env=env,
                cores=grant.pinned_cores,
                grace_s=self.ctx.grace_s,
                resources=grant.describe(),
            )
        )
        self._running[task] = (leg, grant, line)

    def _admit(self, tg: asyncio.TaskGroup, ready: list[Leg]) -> list[Leg]:
        """Start every ready leg that may start; return the ones still waiting."""
        waiting: list[Leg] = []
        order = start_order(ready, self._paths)
        for position, leg in enumerate(order):
            if self._changed:
                self._settle(leg, f'not started: the checkout changed ({self._changed})')
                self._sorter.done(leg.id)
                continue
            gate = self._gate(leg, [*waiting, *order[position + 1 :]])
            grant = None if gate else self.pool.try_acquire(leg)
            if grant is None:
                since = self._waiting_since.setdefault(leg.id, time.monotonic())
                if gate and time.monotonic() - since > self.ctx.gate_max_wait_s:
                    self._settle(
                        leg, f'{gate} for over {self.ctx.gate_max_wait_s:.0f} s', Verdict.BLOCKED
                    )
                    self._sorter.done(leg.id)
                    continue
                waiting.append(leg)
                continue
            self._start(tg, leg, grant)
        return waiting

    # -- the loop ----------------------------------------------------------------------------
    def _collect(self, task: asyncio.Task[runner.LegResult]) -> None:
        leg, grant, line = self._running.pop(task)
        self.pool.release(grant)
        if line:
            self.coord.remove(line)
        result = task.result()
        key = self._keys.get(leg.id, '')
        if key:
            result = dataclasses.replace(result, key=key)
        changed = self.ctx.checkout() if self.ctx.checkout else None
        if changed:
            # Another writer committed or edited in this checkout: what the leg tested is
            # unknown, so it is no evidence, and no further leg starts.
            self._changed = changed
            note = f'the checkout changed while it ran ({changed}): not evidence'
            result = dataclasses.replace(result, verdict=Verdict.FAIL, note=note)
        self._finish(result)
        self._sorter.done(leg.id)

    async def _loop(self, tg: asyncio.TaskGroup) -> None:
        waiting: list[Leg] = []
        while self._sorter.is_active():
            for leg_id in self._sorter.get_ready():
                leg = self.table.legs[leg_id]
                key = self.store.key(leg, leg.expand(self.ctx.values)) if leg.cacheable else None
                if self._decided_without_running(leg, key):
                    self._sorter.done(leg_id)
                    continue
                if key:
                    self._keys[leg_id] = key
                waiting.append(leg)
            waiting = self._admit(tg, waiting)
            if not self._running:
                if not waiting:
                    continue
                # Only gates hold the waiting legs: poll them on a bounded interval.
                await asyncio.sleep(self.ctx.gate_poll_s)
                continue
            timeout = self.ctx.gate_poll_s if waiting else None
            done, _ = await asyncio.wait(
                self._running, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
            )
            for task in done:
                self._collect(task)

    async def run(self) -> list[runner.LegResult]:
        """Run every selected leg once; return the results in the order they ended."""
        self.ctx.out.mkdir(parents=True, exist_ok=True)
        runner.append_line(self.ctx.out / 'timeline.tsv', '\t'.join(runner.TIMELINE_COLUMNS))
        (self.ctx.out / 'status.tsv').touch()
        self._sorter.prepare()
        try:
            async with asyncio.TaskGroup() as tg:
                await self._loop(tg)
        finally:
            self._close_out()
        return list(self.results.values())

    def _close_out(self) -> None:
        """After an interrupt: running legs are ABORT, legs never started are NOT-RUN."""
        now = runner.utcnow()
        for leg, grant, line in self._running.values():
            if line:
                self.coord.remove(line)
            self.pool.release(grant)
            self._finish(
                runner.LegResult(leg.id, Verdict.ABORT, now, now, None, 'interrupted; SIGTERM sent')
            )
        self._running.clear()
        for leg_id in self.ids:
            if leg_id not in self.results:
                self._settle(self.table.legs[leg_id], 'not started: the run ended first')


def simulate(table: Table, ids: list[str], pool: ResourcePool) -> list[tuple[str, int, int, str]]:
    """The predicted schedule from each leg's ``expected_s``: (leg, start_s, end_s, resources).

    Uses the same pool, start order and wide-leg hold (:func:`overtaken`) as a real run,
    without the host gates or reuse. A leg that cannot run (pending, never fits, or a dependency
    that cannot run) has ``start_s == -1`` and its reason in the last field.
    """
    sorter = graphlib.TopologicalSorter(
        {i: [d for d in table.legs[i].order_deps if d in ids] for i in ids}
    )
    sorter.prepare()
    paths = critical_paths(table, ids)
    now, ready, rows = 0, [], []
    running: list[tuple[int, str, Grant]] = []
    dead: set[str] = set()
    while sorter.is_active():
        for leg_id in sorter.get_ready():
            leg = table.legs[leg_id]
            if leg.group:
                rows.append((leg_id, now, now, f'group of {len(leg.deps)} hook shards'))
                sorter.done(leg_id)
                continue
            reason = (
                ('dependency cannot run' if dead.intersection(leg.deps) else None)
                or leg.pending
                or pool.never_fits(leg)
            )
            if reason:
                dead.add(leg_id)
                rows.append((leg_id, -1, -1, reason))
                sorter.done(leg_id)
            else:
                ready.append(leg)
        still: list[Leg] = []
        order = start_order(ready, paths)
        for position, leg in enumerate(order):
            held = overtaken(leg, [*still, *order[position + 1 :]], GATE_MAX_WAIT_S)
            grant = None if held else pool.try_acquire(leg)
            if grant is None:
                still.append(leg)
            else:
                heapq.heappush(running, (now + leg.expected_s, leg.id, grant))
                rows.append((leg.id, now, now + leg.expected_s, grant.describe()))
        ready = still
        if not running:
            if ready:
                raise RuntimeError(f'no leg can start: {", ".join(lg.id for lg in ready)}')
            continue
        now, leg_id, grant = heapq.heappop(running)
        pool.release(grant)
        sorter.done(leg_id)
    return rows
