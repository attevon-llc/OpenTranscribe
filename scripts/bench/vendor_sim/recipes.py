"""Seeded perturbations of a clean timeline (plan section 5.4): what a vendor gets wrong.

Every recipe is a pure function of the timeline, its argument and the seed, applied to labels
only. ``clean`` is the reference turns as a vendor would deliver them if it were perfect.

==============  ============================================================================
``clean``       the reference turns (a participant's overlapping turns joined)
``shift:D``     every boundary moved by ``D`` seconds (clock offset), clamped to the recording
``late_off:D``  every end extended by ``D`` seconds (a late ``speech_off``)
``coarse:G``    same-participant turns closer than ``G`` s merged, then turns under 0.5 s dropped
``active_only`` in an overlap the speaker who started first keeps the whole region
``join_late:S`` the first ``S`` seconds of one participant removed (``@A`` names it; else seeded)
``room:A+B``    participants ``A`` and ``B`` become one device holding both voices
==============  ============================================================================
"""

from __future__ import annotations

import itertools
import random
from dataclasses import replace
from typing import cast

from vendor_sim import spans as sp
from vendor_sim.model import Participant, Timeline
from vendor_sim.spans import Span


class SeededRandom(random.Random):
    """Seeded generator for reproducible fixtures; never used for secrets."""


NAMES = ('clean', 'shift', 'late_off', 'coarse', 'active_only', 'join_late', 'room')
COARSE_MIN_TURN_S = 0.5  # cue-level sources do not report anything shorter


def _split(spec: str) -> tuple[str, str]:
    name, _, arg = spec.partition(':')
    if name not in NAMES:
        raise ValueError(f'unknown recipe {spec!r}; recipes: {", ".join(NAMES)}')
    return name, arg


def slug(spec: str) -> str:
    """A file-safe name for a recipe: ``room:A+B`` is ``room_A+B``, ``shift:+0.5`` is ``shift_+0.5``."""
    return spec.replace(':', '_').replace('@', '_at_').replace('/', '_')


def _label(participant: Participant) -> str:
    return cast(str, participant.id.partition(':')[2] or participant.id)


def _find(timeline: Timeline, token: str) -> Participant:
    for p in timeline.participants:
        if token in (p.id, _label(p)):
            return p
    raise ValueError(
        f'{timeline.recording_id}: no participant {token!r} (have {[p.id for p in timeline.participants]})'
    )


def _replace(timeline: Timeline, participants: list[Participant], spec: str) -> Timeline:
    return replace(timeline, recipe=spec, participants=tuple(participants))


def _turns(participant: Participant, turns: list[Span]) -> Participant:
    return replace(participant, turns=tuple((sp.rnd(a), sp.rnd(b)) for a, b in sp.merge(turns)))


def _shift(t: Timeline, delta: float, spec: str) -> Timeline:
    out = [
        _turns(p, sp.clamp([(a + delta, b + delta) for a, b in p.turns], 0.0, t.duration_s))
        for p in t.participants
    ]
    return _replace(t, out, spec)


def _late_off(t: Timeline, delta: float, spec: str) -> Timeline:
    out = [
        _turns(p, sp.clamp([(a, b + delta) for a, b in p.turns], 0.0, t.duration_s))
        for p in t.participants
    ]
    return _replace(t, out, spec)


def _coarse(t: Timeline, gap: float, spec: str) -> Timeline:
    out = []
    for p in t.participants:
        joined = sp.merge(p.turns, gap=gap)
        out.append(_turns(p, [s for s in joined if s[1] - s[0] >= COARSE_MIN_TURN_S]))
    return _replace(t, out, spec)


def _active_only(t: Timeline, spec: str) -> Timeline:
    """Walk the turns in start order; each loses what an earlier-starting other participant holds."""
    ordered = sorted(
        ((a, b, i) for i, p in enumerate(t.participants) for a, b in sp.merge(p.turns)),
    )
    held: list[tuple[Span, int]] = []
    kept: list[list[Span]] = [[] for _ in t.participants]
    for a, b, i in ordered:
        others = [s for s, owner in held if owner != i]
        for piece in sp.subtract([(a, b)], others):
            kept[i].append(piece)
            held.append((piece, i))
    return _replace(t, [_turns(p, kept[i]) for i, p in enumerate(t.participants)], spec)


def _join_late(t: Timeline, seconds: float, target: str, seed: int, spec: str) -> Timeline:
    if target:
        chosen = _find(t, target).id
    else:
        eligible = sorted(p.id for p in t.participants if any(a < seconds for a, _ in p.turns))
        if not eligible:
            raise ValueError(f'{t.recording_id}: nobody speaks before {seconds} s')
        chosen = SeededRandom(f'{seed}:{t.recording_id}').choice(eligible)
    out = [
        _turns(p, sp.subtract(p.turns, [(0.0, seconds)])) if p.id == chosen else p
        for p in t.participants
    ]
    return _replace(t, out, spec)


def _room(t: Timeline, pair: str, spec: str) -> Timeline:
    tokens = pair.split('+')
    if len(tokens) != 2 or tokens[0] == tokens[1]:
        raise ValueError(f'room needs two different participants, A+B: {spec!r}')
    first, second = (_find(t, tok) for tok in tokens)
    shared = Participant(
        first.id, first.members + second.members, tuple(sp.merge([*first.turns, *second.turns]))
    )
    out = [shared if p.id == first.id else p for p in t.participants if p.id != second.id]
    return _replace(t, out, spec)


def apply_recipe(timeline: Timeline, spec: str, seed: int) -> Timeline:
    """``timeline`` perturbed by ``spec``; the result names the recipe and the seed."""
    name, arg = _split(spec)
    base = replace(timeline, recipe='clean', seed=seed)
    base = _replace(base, [_turns(p, list(p.turns)) for p in base.participants], 'clean')
    if name == 'clean':
        return base
    if name == 'active_only':
        return _active_only(base, spec)
    if not arg:
        raise ValueError(f'recipe {name!r} needs an argument: {spec!r}')
    if name == 'room':
        return _room(base, arg, spec)
    value, _, target = arg.partition('@')
    number = float(value)
    if name == 'shift':
        return _shift(base, number, spec)
    if name == 'late_off':
        return _late_off(base, number, spec)
    if name == 'coarse':
        return _coarse(base, number, spec)
    return _join_late(base, number, target, seed, spec)


def room_recipes(timeline: Timeline) -> list[str]:
    """``room:A+B`` for every pair of participants (six for a four-person meeting)."""
    labels = sorted(_label(p) for p in timeline.participants)
    return [f'room:{a}+{b}' for a, b in itertools.combinations(labels, 2)]
