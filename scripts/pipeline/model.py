"""The leg table of the pipeline: dataclasses, the ``legs.toml`` loader and its validator.

A leg is one command (an existing script, never test logic) with the resources it holds while it
runs, the legs it waits for, the modes that select it and the exit-code contract its verdict is
read by. ``load`` returns a :class:`Table`; every problem in the file is collected and raised
together as :class:`TableError`, so one run shows them all.
"""

from __future__ import annotations

import dataclasses
import enum
import graphlib
import re
import shlex
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import hooks

MODES = ('check', 'prep', 'round')
#: How a leg's exit code is read (the two contracts of ``scripts/test/test-matrix.sh``).
CONTRACTS = ('standard', 'smoke')
#: What a leg's result-reuse key covers: the whole tree, declared globs, tree plus image ids.
INPUT_CLASSES = ('L1', 'L2', 'S', 'none')
#: ``scan`` keys on the scanner versions and the UTC day (cache.py), so a scan PASS ages out daily.
ENV_CLASSES = ('python', 'node', 'rust', 'hooks', 'stack', 'scan', 'none')
#: Exclusive resources a leg may hold. ``ports:<block>`` is checked by pattern.
SINGLETONS = ('stock', 'docker-build', 'browser', 'release-gate')
#: ``gpu`` is one engine slot, ``gpu:N`` one slot on each of N distinct booked cards (a leg that
#: tests N cards; never placed on fewer), ``gpu:shards`` the largest of :data:`SHARD_COUNTS` slots
#: the pool holds, several on one card allowed (the sharded ``test`` leg,
#: scripts/release/test-shards.sh), ``gpu:card+1`` every slot of one card plus one slot on another
#: (a process that takes most of a card's memory, such as a vLLM, beside an engine), ``gpu:card``
#: every slot of one card and nothing else (a check that refuses a card any other process uses,
#: such as the Helm GPU install).
_GPU = re.compile(r'gpu(?::([1-9][0-9]*|shards|card\+1|card))?')
WHOLE_CARD = 'gpu:card+1'
ONE_CARD = 'gpu:card'
SHARD_COUNTS = (4, 2, 1)
PLACEHOLDERS = ('version', 'head')
#: A group leg runs no command: it passes when every pre-commit hook shard of its stage passed.
GROUPS = ('pre-commit', 'pre-push')
_PORTS = re.compile(r'ports:[a-z0-9][a-z0-9-]*')
_PLACEHOLDER = re.compile(r'\{([a-z_]+)\}')
_CORE_RANGE = re.compile(r'(\d+)-(\d+)')


#: The verdict of one leg, as written to ``timeline.tsv``.
Verdict = enum.StrEnum(
    'Verdict',
    [
        ('PASS', 'PASS'),
        ('FAIL', 'FAIL'),
        ('SKIP', 'SKIP'),
        ('BLOCKED', 'BLOCKED'),
        ('ABORT', 'ABORT'),
        ('REUSED', 'REUSED'),
        ('NOT_RUN', 'NOT-RUN'),
    ],
)


#: Verdicts that satisfy a dependency.
GREEN = frozenset({Verdict.PASS, Verdict.REUSED})


class TableError(ValueError):
    """``legs.toml`` is not a valid leg table; the message lists every problem."""


@dataclass(frozen=True)
class Track:
    """A set of CPU cores legs are packed onto; ``pin`` runs them under ``taskset``."""

    name: str
    cores: tuple[int, ...]
    pin: bool


def open_tracks(tracks: dict[str, Track]) -> list[str]:
    """The tracks a leg that names none may use: the pinned ones, or all when none is pinned.

    An unpinned track is the core budget of the legs that name it (the stacks).
    """
    return [name for name, track in tracks.items() if track.pin] or list(tracks)


@dataclass(frozen=True)
class Leg:
    """One row of ``legs.toml``."""

    id: str
    description: str
    command: str
    modes: tuple[str, ...]
    timeout_s: int
    expected_s: int
    deps: tuple[str, ...] = ()
    #: Legs that must have ended first, whatever their verdict (ordering only, never a gate).
    after: tuple[str, ...] = ()
    cpu: int = 1
    track: str | None = None
    resources: tuple[str, ...] = ()
    contract: str = 'standard'
    inputs: str = 'L1'
    input_globs: tuple[str, ...] = ()
    env_class: str = 'none'
    matrix: str | None = None
    cacheable: bool = True
    pending: str | None = None
    proof_env: dict[str, str] = field(default_factory=dict)
    group: str | None = None

    def expand(self, values: dict[str, str]) -> str:
        """The command with ``{version}`` and ``{head}`` replaced by shell-quoted values."""
        return _PLACEHOLDER.sub(lambda m: shlex.quote(values[m.group(1)]), self.command)

    @property
    def singletons(self) -> tuple[str, ...]:
        """The exclusive resources (stock, ports, browser ...) this leg holds."""
        return tuple(r for r in self.resources if not _GPU.fullmatch(r))

    @property
    def sharded(self) -> bool:
        """True for ``gpu:shards``: the pool decides the slot count (4, 2 or 1)."""
        return 'gpu:shards' in self.resources

    @property
    def whole_card(self) -> bool:
        """True for ``gpu:card+1``: the pool grants every slot of one card plus one of another."""
        return WHOLE_CARD in self.resources

    @property
    def one_card(self) -> bool:
        """True for ``gpu:card``: the pool grants every slot of one card, and only that card."""
        return ONE_CARD in self.resources

    @property
    def gpu_slots(self) -> int:
        """The GPU slots the leg asks for (``gpu:shards`` asks for the most it can use).

        ``gpu:card+1`` answers its least, two, and ``gpu:card`` one (a card's size is the pool's to say).
        """
        for res in self.resources:
            found = _GPU.fullmatch(res)
            if found:
                count = found.group(1)
                if count == 'card+1':
                    return 2
                if count == 'card':
                    return 1
                return max(SHARD_COUNTS) if count == 'shards' else int(count or 1)
        return 0

    @property
    def order_deps(self) -> tuple[str, ...]:
        """Everything the leg waits for: its deps and its ``after`` legs."""
        return (*self.deps, *(a for a in self.after if a not in self.deps))


@dataclass(frozen=True)
class Table:
    """The validated leg table."""

    legs: dict[str, Leg]
    tracks: dict[str, Track]

    def in_mode(self, mode: str) -> list[Leg]:
        """The legs a mode selects, in file order."""
        return [leg for leg in self.legs.values() if mode in leg.modes]

    def closure(self, ids: list[str]) -> list[str]:
        """``ids`` plus every leg they depend on, transitively, in file order."""
        wanted: set[str] = set()
        stack = list(ids)
        while stack:
            leg_id = stack.pop()
            if leg_id not in wanted:
                wanted.add(leg_id)
                stack.extend(self.legs[leg_id].deps)
        return [leg_id for leg_id in self.legs if leg_id in wanted]


def parse_cores(text: str) -> tuple[int, ...]:
    """``"0-15"`` or ``"3"`` to a tuple of core numbers (the ``taskset -c`` list syntax)."""
    cores: list[int] = []
    for part in text.split(','):
        part = part.strip()
        span = _CORE_RANGE.fullmatch(part)
        if span:
            cores.extend(range(int(span.group(1)), int(span.group(2)) + 1))
        elif part.isdigit():
            cores.append(int(part))
        else:
            raise TableError(f'bad core list {text!r}')
    return tuple(cores)


def _tuple(raw: dict[str, Any], key: str) -> tuple[str, ...]:
    return tuple(str(x) for x in raw.get(key, ()))


def _leg(raw: dict[str, Any]) -> Leg:
    return Leg(
        id=str(raw['id']),
        description=str(raw.get('description', '')),
        command=str(raw.get('command', '')),
        modes=_tuple(raw, 'modes'),
        timeout_s=int(raw['timeout_s']),
        expected_s=int(raw['expected_s']),
        deps=_tuple(raw, 'deps'),
        after=_tuple(raw, 'after'),
        cpu=int(raw.get('cpu', 1)),
        track=raw.get('track'),
        resources=_tuple(raw, 'resources'),
        contract=str(raw.get('contract', 'standard')),
        inputs=str(raw.get('inputs', 'L1')),
        input_globs=_tuple(raw, 'input_globs'),
        env_class=str(raw.get('env_class', 'none')),
        matrix=raw.get('matrix'),
        cacheable=bool(raw.get('cacheable', True)),
        pending=raw.get('pending'),
        proof_env={str(k): str(v) for k, v in raw.get('proof_env', {}).items()},
        group=raw.get('group'),
    )


#: The bound of one hook shard (the longest measured hook is about 230 s).
HOOK_TIMEOUT_S = 1800


def _with_hook_shards(legs: dict[str, Leg]) -> dict[str, Leg]:
    """Add one leg per pre-commit hook for every group leg, and make the group wait for them.

    The shards come from ``hooks.hook_legs`` (the partition of test-matrix legs 1.1 and 1.1b,
    proven by ``test_pipeline_hooks.py``), so the hook list is never copied into ``legs.toml``.
    """
    groups = [leg for leg in legs.values() if leg.group in GROUPS]
    if not groups:
        return legs
    out: dict[str, Leg] = {}
    for leg in legs.values():
        if leg.group in GROUPS:
            shards = [
                Leg(
                    id=h.leg_id,
                    description=f'pre-commit hook {h.hook_id} ({h.stage})',
                    command=shlex.join(h.argv),
                    modes=leg.modes,
                    timeout_s=HOOK_TIMEOUT_S,
                    expected_s=h.expected_s,
                    cpu=h.cpu,
                    env_class='hooks',
                )
                for h in hooks.hook_legs(leg.group)
            ]
            out.update((shard.id, shard) for shard in shards)
            leg = dataclasses.replace(leg, deps=(*leg.deps, *(x.id for x in shards)))
        out[leg.id] = leg
    return out


def _leg_problems(leg: Leg, table: Table) -> list[str]:
    where = f'leg {leg.id}'
    found = [f'{where}: unknown mode {m!r}' for m in leg.modes if m not in MODES]
    if leg.group not in (None, *GROUPS):
        found.append(f'{where}: group {leg.group!r} is not one of {", ".join(GROUPS)}')
    if bool(leg.group) == bool(leg.command):
        found.append(f'{where}: needs a command, or a group (and then no command)')
    if not leg.modes:
        found.append(f'{where}: no mode selects it')
    for key, value, allowed in (
        ('contract', leg.contract, CONTRACTS),
        ('inputs', leg.inputs, INPUT_CLASSES),
        ('env_class', leg.env_class, ENV_CLASSES),
    ):
        if value not in allowed:
            found.append(f'{where}: {key} {value!r} is not one of {", ".join(allowed)}')
    if leg.inputs == 'L2' and not leg.input_globs:
        found.append(f'{where}: inputs L2 needs input_globs')
    if leg.timeout_s <= 0 or leg.expected_s <= 0 or leg.expected_s > leg.timeout_s:
        found.append(f'{where}: needs 0 < expected_s <= timeout_s')
    return found + _dep_problems(leg, table) + _resource_problems(leg, table)


def _dep_problems(leg: Leg, table: Table) -> list[str]:
    where = f'leg {leg.id}'
    found = [f'{where}: unknown dependency {d!r}' for d in leg.deps if d not in table.legs]
    found += [f'{where}: unknown after leg {a!r}' for a in leg.after if a not in table.legs]
    for dep in (table.legs[d] for d in leg.deps if d in table.legs):
        missing = [m for m in leg.modes if m not in dep.modes]
        if missing:
            found.append(f'{where}: dependency {dep.id} is not in mode {", ".join(missing)}')
    found += [
        f'{where}: unknown placeholder {{{name}}}'
        for name in _PLACEHOLDER.findall(leg.command)
        if name not in PLACEHOLDERS
    ]
    found += [
        f'{where}: proof_env names unknown leg {v!r}'
        for v in leg.proof_env.values()
        if v not in table.legs
    ]
    return found


def _resource_problems(leg: Leg, table: Table) -> list[str]:
    where = f'leg {leg.id}'
    found = [
        f'{where}: unknown resource {res!r}'
        for res in leg.resources
        if res not in SINGLETONS and not _GPU.fullmatch(res) and not _PORTS.fullmatch(res)
    ]
    if sum(bool(_GPU.fullmatch(r)) for r in leg.resources) > 1:
        found.append(
            f'{where}: name one GPU resource (gpu, gpu:N, gpu:shards, gpu:card+1 or gpu:card)'
        )
    if leg.track is not None:
        track = table.tracks.get(leg.track)
        if track is None:
            found.append(f'{where}: unknown track {leg.track!r}')
        elif leg.cpu > len(track.cores):
            found.append(f'{where}: cpu {leg.cpu} exceeds track {leg.track} ({len(track.cores)})')
    widest = max((len(table.tracks[n].cores) for n in open_tracks(table.tracks)), default=0)
    if leg.cpu < 1 or (leg.track is None and leg.cpu > widest):
        found.append(f'{where}: cpu {leg.cpu} fits no track')
    return found


def validate(table: Table) -> None:
    """Raise :class:`TableError` naming every problem: ids, deps, cycles, resources, tracks."""
    problems: list[str] = []
    for leg in table.legs.values():
        problems += _leg_problems(leg, table)
    if not problems:
        try:
            graphlib.TopologicalSorter({k: v.order_deps for k, v in table.legs.items()}).prepare()
        except graphlib.CycleError as exc:
            problems.append(f'dependency cycle: {" -> ".join(exc.args[1])}')
    if problems:
        raise TableError('\n'.join(problems))


def load(path: Path) -> Table:
    """Read and validate ``legs.toml``."""
    with path.open('rb') as fh:
        raw = tomllib.load(fh)
    rows = raw.get('leg', [])
    ids = [str(r.get('id')) for r in rows]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        raise TableError(f'duplicate leg ids: {", ".join(dupes)}')
    try:
        legs = {leg.id: leg for leg in (_leg(r) for r in rows)}
    except KeyError as exc:
        raise TableError(f'a leg lacks the required key {exc}') from exc
    legs = _with_hook_shards(legs)
    tracks = {
        name: Track(name, parse_cores(str(spec['cores'])), bool(spec.get('pin', True)))
        for name, spec in raw.get('tracks', {}).items()
    }
    table = Table(legs, tracks)
    validate(table)
    return table


def duplicate_commands(legs: list[Leg], values: dict[str, str]) -> list[str]:
    """Expanded command lines that more than one of ``legs`` would run (a planning error)."""
    seen: dict[str, str] = {}
    found: list[str] = []
    for leg in legs:
        if leg.group:
            continue
        line = leg.expand(values)
        if line in seen:
            found.append(f'legs {seen[line]} and {leg.id} both run: {line}')
        else:
            seen[line] = leg.id
    return found
