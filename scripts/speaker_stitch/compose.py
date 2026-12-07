"""Turn a clip catalogue plus a seed into a conversation plan (the manifest placements).

Composition is the only place randomness is used. Everything downstream (rendering, RTTM)
reads the resulting integer-sample placements, so a manifest alone reproduces a conversation.
"""

from __future__ import annotations

import random
from collections import deque
from dataclasses import asdict, dataclass, field
from typing import Any

from .audio import SAMPLE_RATE
from .clips import Clip

PATTERNS = (
    'round_robin',
    'random_turns',
    'return_after_gap',
    'interjections',
    'long_monologue',
)
LEAD_S = 0.5


@dataclass(frozen=True)
class ComposeParams:
    """Knobs of one conversation; all of them are recorded in the manifest."""

    pattern: str
    n_speakers: int
    seed: int
    turns_per_speaker: int = 2
    turn_min_s: float = 2.0
    turn_max_s: float = 12.0
    min_clips: int = 4
    gap_min_ms: int = 200
    gap_max_ms: int = 800
    return_gap_s: float = 60.0
    interjection_max_s: float = 1.0
    interjection_gap_ms: int = 100
    monologue_s: float = 120.0
    overlap_s: float = 0.0
    overlap_every: int = 0


@dataclass
class Placement:
    """One clip dropped on the timeline (all positions in samples)."""

    label: str
    clip: Clip
    src_start: int
    n_samples: int
    offset: int
    overlap_prev: bool = False

    def to_json(self) -> dict[str, Any]:
        """Manifest record of this placement."""
        c = self.clip
        return {
            'label': self.label,
            'dataset': c.dataset,
            'meeting': c.meeting,
            'audio_rel': c.audio_rel,
            'source_sha256': c.sha256,
            'src_start': self.src_start,
            'n_samples': self.n_samples,
            'offset': self.offset,
            'overlap_prev': self.overlap_prev,
        }


@dataclass
class _Builder:
    params: ComposeParams
    rng: random.Random
    labels: list[str]
    keys: list[str]
    pools: dict[str, list[Clip]]
    placements: list[Placement] = field(default_factory=list)
    return_gaps: list[float] = field(default_factory=list)
    reuse: int = 0
    _queues: dict[str, deque[Clip]] = field(default_factory=dict)
    _cursor: int = int(LEAD_S * SAMPLE_RATE)
    last_end: dict[str, int] = field(default_factory=dict)
    last_speaker: int | None = None

    def _next_clip(self, spk: str, lo_s: float, hi_s: float) -> Clip:
        pool = [c for c in self.pools[spk] if lo_s <= c.duration_s <= hi_s] or self.pools[spk]
        key = f'{spk}|{lo_s}|{hi_s}'
        queue = self._queues.get(key)
        if not queue:
            if queue is not None:
                self.reuse += 1
            shuffled = list(pool)
            self.rng.shuffle(shuffled)
            queue = self._queues[key] = deque(shuffled)
        return queue.popleft()

    def turn(self, idx: int, kind: str = 'normal', piece: Clip | None = None) -> None:
        """Append a turn by speaker ``idx``.

        ``kind`` is ``normal`` (a clip of turn length), ``interjection`` (cut to at most
        ``interjection_max_s``) or ``piece`` (the explicit ``piece`` clip of a monologue).
        """
        p = self.params
        spk = self.keys[idx]
        if kind == 'interjection':
            clip = self._next_clip(spk, 0.0, p.interjection_max_s)
            cap_ms = self.rng.randint(500, int(p.interjection_max_s * 1000))
            n, gap_ms = min(clip.n_samples, cap_ms * SAMPLE_RATE // 1000), p.interjection_gap_ms
        elif kind == 'piece' and piece is not None:
            clip, n, gap_ms = piece, piece.n_samples, 150
        else:
            clip = self._next_clip(spk, p.turn_min_s, p.turn_max_s)
            n, gap_ms = clip.n_samples, self.rng.randint(p.gap_min_ms, p.gap_max_ms)
        offset, overlap = self._cursor + gap_ms * SAMPLE_RATE // 1000, False
        prev = self.placements[-1] if self.placements else None
        ov = int(p.overlap_s * SAMPLE_RATE)
        if (
            prev is not None
            and kind == 'normal'
            and ov > 0
            and p.overlap_every > 0
            and len(self.placements) % p.overlap_every == 0
            and self.last_speaker != idx
            and min(prev.n_samples, n) >= 2 * ov
        ):
            offset, overlap = prev.offset + prev.n_samples - ov, True
        self.placements.append(Placement(self.labels[idx], clip, clip.start, n, offset, overlap))
        self._cursor = max(self._cursor, offset + n)
        self.last_end[self.labels[idx]] = offset + n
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
                others = [i for i in range(n) if i != main]
                b.turn(b.rng.choice(others) if others else main, 'interjection')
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
    catalogue: dict[str, list[Clip]], p: ComposeParams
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
    rng = random.Random(p.seed)
    keys = rng.sample(pool, p.n_speakers)
    labels = speaker_labels(p.n_speakers)
    b = _Builder(p, rng, labels, keys, {k: catalogue[k] for k in keys})
    _PATTERN_FUNCS[p.pattern](b)
    stats = {
        'n_placements': len(b.placements),
        'clip_pool_refills': b.reuse,
        'n_overlaps': sum(x.overlap_prev for x in b.placements),
        'return_gaps_s': b.return_gaps,
        'params': asdict(p),
    }
    return keys, b.placements, stats
