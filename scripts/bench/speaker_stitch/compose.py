"""Turn a clip catalogue plus a seed into a conversation plan (the manifest placements).

Composition is the only place randomness is used. Everything downstream (rendering, RTTM)
reads the resulting integer-sample placements, so a manifest alone reproduces a conversation.
"""

from __future__ import annotations

import random
from dataclasses import asdict, dataclass, field
from typing import Any

from .audio import SAMPLE_RATE
from .clips import Clip


class SeededRandom(random.Random):
    """Seeded generator for reproducible fixtures; never used for secrets."""


PATTERNS = (
    'round_robin',
    'random_turns',
    'return_after_gap',
    'interjections',
    'long_monologue',
)
LEAD_S = 1.0
TRAIL_S = 1.0


@dataclass(frozen=True)
class ConversationModel:
    """Empirical quantile tables measured from real meetings (see ``measure.py``)."""

    fto_s: tuple[float, ...]
    pause_s: tuple[float, ...]
    run_s: tuple[float, ...]
    snr_db: float

    @classmethod
    def from_stats(cls, stats: dict[str, Any]) -> ConversationModel:
        """Build from the committed ``conversation_stats.json`` document."""
        return cls(
            tuple(stats['fto_s']['quantiles']),
            tuple(stats['pause_s']['quantiles']),
            tuple(stats['run_s']['quantiles']),
            float(stats['snr_db']['median']),
        )


def sample_quantiles(table: tuple[float, ...], u: float) -> float:
    """Inverse-CDF draw: linear interpolation in an evenly spaced quantile table."""
    pos = u * (len(table) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(table) - 1)
    return table[lo] + (table[hi] - table[lo]) * (pos - lo)


@dataclass(frozen=True)
class ComposeParams:
    """Knobs of one conversation; all of them are recorded in the manifest."""

    pattern: str
    n_speakers: int
    seed: int
    turns_per_speaker: int = 2
    turn_min_s: float = 0.5
    turn_max_s: float = 15.0
    min_clips: int = 4
    return_gap_s: float = 60.0
    interjection_max_s: float = 1.0
    monologue_s: float = 120.0
    overlap_s: float = 0.0
    overlap_every: int = 0


@dataclass
class Placement:
    """One clip on the timeline; ``offset`` is the core start, all positions in samples.

    ``pre``/``post`` (the snapped roll before and after the core) and ``gain_db`` are filled
    by :func:`speaker_stitch.finalize.finalize_placements`.
    """

    label: str
    clip: Clip
    offset: int
    overlap_prev: bool = False
    pre: int = 0
    post: int = 0
    gain_db: float = 0.0

    @property
    def n_samples(self) -> int:
        """Core length (the labelled speech)."""
        return self.clip.n_samples

    def to_json(self) -> dict[str, Any]:
        """Manifest record of this placement."""
        c = self.clip
        return {
            'label': self.label,
            'dataset': c.dataset,
            'meeting': c.meeting,
            'audio_rel': c.audio_rel,
            'source_sha256': c.sha256,
            'src_start': c.start,
            'n_samples': c.n_samples,
            'offset': self.offset,
            'pre': self.pre,
            'post': self.post,
            'gain_db': self.gain_db,
            'overlap_prev': self.overlap_prev,
        }


@dataclass
class _Builder:
    params: ComposeParams
    model: ConversationModel
    rng: random.Random
    labels: list[str]
    keys: list[str]
    pools: dict[str, list[Clip]]
    placements: list[Placement] = field(default_factory=list)
    return_gaps: list[float] = field(default_factory=list)
    reuse: int = 0
    _used: dict[str, set[Clip]] = field(default_factory=dict)
    _cursor: int = int(LEAD_S * SAMPLE_RATE)
    last_end: dict[str, int] = field(default_factory=dict)
    last_speaker: int | None = None

    def _pick(self, spk: str, lo_s: float, hi_s: float, target_s: float) -> Clip:
        used = self._used.setdefault(spk, set())
        pool = [c for c in self.pools[spk] if lo_s <= c.duration_s <= hi_s]
        fresh = [c for c in pool if c not in used]
        if not fresh:
            if not pool:
                raise ValueError(f'{spk} has no clip with a core of {lo_s:.1f}-{hi_s:.1f} s')
            self.reuse += 1
            used.difference_update(pool)
            fresh = pool
        clip = min(fresh, key=lambda c: abs(c.duration_s - target_s))
        used.add(clip)
        return clip

    def can_interject(self, idx: int) -> bool:
        """True if speaker ``idx`` has a clip short enough for an interjection."""
        return any(
            c.duration_s <= self.params.interjection_max_s for c in self.pools[self.keys[idx]]
        )

    def turn(self, idx: int, kind: str = 'normal', piece: Clip | None = None) -> None:
        """Append a turn by speaker ``idx``.

        ``kind`` is ``normal`` (core length drawn from the measured run lengths),
        ``interjection`` (a clip whose core is at most ``interjection_max_s``) or ``piece``
        (the explicit ``piece`` clip of a monologue). The start is placed relative to the end
        of the previous turn using the measured floor-transfer offsets (negative = overlap) or,
        for the same speaker, the measured within-speaker pauses.
        """
        p, m = self.params, self.model
        spk = self.keys[idx]
        target = min(p.turn_max_s, max(p.turn_min_s, sample_quantiles(m.run_s, self.rng.random())))
        if kind == 'interjection':
            clip = self._pick(spk, 0.0, p.interjection_max_s, p.interjection_max_s)
        elif kind == 'piece' and piece is not None:
            clip = piece
        else:
            clip = self._pick(spk, p.turn_min_s, p.turn_max_s, target)
        prev = self.placements[-1] if self.placements else None
        overlap = False
        if prev is None:
            offset = self._cursor
        else:
            prev_end = prev.offset + prev.n_samples
            if self.last_speaker == idx:
                gap = max(0.0, sample_quantiles(m.pause_s, self.rng.random()))
            else:
                gap = sample_quantiles(m.fto_s, self.rng.random())
            ov = int(p.overlap_s * SAMPLE_RATE)
            if (
                ov > 0
                and p.overlap_every > 0
                and kind == 'normal'
                and len(self.placements) % p.overlap_every == 0
                and self.last_speaker != idx
            ):
                gap = -p.overlap_s
            shift = int(round(gap * SAMPLE_RATE))
            limit = min(prev.n_samples, clip.n_samples) // 2
            offset = prev_end + max(shift, -limit)
            overlap = offset < prev_end
        self.placements.append(Placement(self.labels[idx], clip, offset, overlap))
        self._cursor = max(self._cursor, offset + clip.n_samples)
        self.last_end[self.labels[idx]] = offset + clip.n_samples
        self.last_speaker = idx

    @property
    def now_s(self) -> float:
        """End of the conversation so far, in seconds."""
        return self._cursor / SAMPLE_RATE

    def gap_since(self, idx: int) -> float:
        """Seconds since speaker ``idx`` last stopped talking (infinite if never)."""
        end = self.last_end.get(self.labels[idx])
        return float('inf') if end is None else (self._cursor - end) / SAMPLE_RATE

    def return_turn(self, idx: int) -> None:
        """A turn by ``idx`` that records the silence since the speaker's previous turn."""
        before = self.last_end[self.labels[idx]]
        self.turn(idx)
        self.return_gaps.append((self.placements[-1].offset - before) / SAMPLE_RATE)


def _round_robin(b: _Builder) -> None:
    n = len(b.labels)
    for _ in range(b.params.turns_per_speaker):
        for i in range(n):
            b.turn(i)


def _random_turns(b: _Builder) -> None:
    n = len(b.labels)
    left = [b.params.turns_per_speaker] * n
    last = -1
    while any(left):
        options = [i for i in range(n) if left[i] and i != last] or [i for i in range(n) if left[i]]
        i = b.rng.choices(options, weights=[left[j] for j in options])[0]
        b.turn(i)
        left[i] -= 1
        last = i


def _return_after_gap(b: _Builder) -> None:
    n = len(b.labels)
    for i in range(n):
        b.turn(i)
    returners = list(range(min(n, max(1, n // 5))))
    for r in returners:
        others = [i for i in range(n) if i != r] or [r]
        k = 0
        while b.gap_since(r) < b.params.return_gap_s:
            cand = others[k % len(others)]
            k += 1
            if cand == b.last_speaker and len(others) > 1:
                cand = others[k % len(others)]
                k += 1
            b.turn(cand)
        b.return_turn(r)


def _interjections(b: _Builder) -> None:
    n = len(b.labels)
    for i in range(n):
        b.turn(i)
    for _ in range(b.params.turns_per_speaker):
        for main in range(n):
            b.turn(main)
            for _ in range(b.rng.randint(1, 3)):
                others = [i for i in range(n) if i != main and b.can_interject(i)]
                if not others:
                    raise ValueError('no other speaker has a clip short enough to interject')
                b.turn(b.rng.choice(others), 'interjection')
            b.turn(main)


def _long_monologue(b: _Builder) -> None:
    n = len(b.labels)
    for i in range(n):
        b.turn(i)
    totals = [sum(c.duration_s for c in pool) for pool in b.pools.values()]
    speaker = max(range(n), key=lambda i: (totals[i], -i))
    if totals[speaker] < b.params.monologue_s:
        raise ValueError(
            f'no speaker has {b.params.monologue_s:.0f} s of clean speech (best {totals[speaker]:.0f})'
        )
    used = {pl.clip for pl in b.placements}
    pool = sorted(
        (c for c in b.pools[b.keys[speaker]] if c not in used), key=lambda c: (c.meeting, c.start)
    )
    start = b.now_s
    for clip in pool:
        b.turn(speaker, 'piece', clip)
        if b.now_s - start >= b.params.monologue_s:
            break
    for _ in range(max(0, b.params.turns_per_speaker - 1)):
        for i in range(n):
            b.turn(i)


_PATTERN_FUNCS = {
    'round_robin': _round_robin,
    'random_turns': _random_turns,
    'return_after_gap': _return_after_gap,
    'interjections': _interjections,
    'long_monologue': _long_monologue,
}


def speaker_labels(n: int) -> list[str]:
    """Reference labels ``S01``..``S<n>`` (zero-padded to a common width)."""
    width = max(2, len(str(n)))
    return [f'S{i + 1:0{width}d}' for i in range(n)]


def eligible_speakers(catalogue: dict[str, list[Clip]], p: ComposeParams) -> list[str]:
    """Speakers with at least ``min_clips`` clips of normal turn length, sorted."""
    return sorted(
        k
        for k, clips in catalogue.items()
        if sum(p.turn_min_s <= c.duration_s <= p.turn_max_s for c in clips) >= p.min_clips
    )


def compose(
    catalogue: dict[str, list[Clip]], p: ComposeParams, model: ConversationModel
) -> tuple[list[str], list[Placement], dict[str, Any]]:
    """Choose ``p.n_speakers`` distinct speakers and lay out their clips.

    Returns:
        ``(speaker_keys, placements, stats)``. Speaker ``keys[i]`` is labelled ``S<i+1>``.

    Raises:
        ValueError: unknown pattern, or fewer eligible speakers than requested.
    """
    if p.pattern not in _PATTERN_FUNCS:
        raise ValueError(f'unknown pattern {p.pattern!r}; choose from {", ".join(PATTERNS)}')
    pool = eligible_speakers(catalogue, p)
    if len(pool) < p.n_speakers:
        raise ValueError(
            f'{p.n_speakers} speakers requested but only {len(pool)} are eligible; widen '
            '--source (e.g. ami:test icsi) or lower --min-clips/--turn-min-s'
        )
    rng = SeededRandom(p.seed)
    keys = rng.sample(pool, p.n_speakers)
    labels = speaker_labels(p.n_speakers)
    b = _Builder(p, model, rng, labels, keys, {k: catalogue[k] for k in keys})
    _PATTERN_FUNCS[p.pattern](b)
    stats = {
        'n_placements': len(b.placements),
        'clip_pool_refills': b.reuse,
        'total_samples': b._cursor + int(TRAIL_S * SAMPLE_RATE),
        'n_overlaps': sum(x.overlap_prev for x in b.placements),
        'return_gaps_s': b.return_gaps,
        'params': asdict(p),
    }
    return keys, b.placements, stats
