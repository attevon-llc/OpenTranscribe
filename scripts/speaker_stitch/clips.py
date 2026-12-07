"""Catalogue of single-speaker clips cut from the AMI / ICSI reference annotations.

A clip is a span of one meeting where exactly one reference speaker talks: the other speakers'
annotated speech, dilated by ``guard_s`` on both sides, is subtracted from the speaker's own
speech. Positions are integer samples at 16 kHz so manifests are exact.

Corpora: AMI and ICSI, CC BY 4.0 (University of Edinburgh); layout and licence notes are in
``<root>/README.md``. Only the audio paths and sha256 values from ``<root>/MANIFEST.tsv`` are
used; nothing is ever written under ``<root>``.
"""

from __future__ import annotations

import csv
import math
from dataclasses import dataclass
from pathlib import Path

from .audio import SAMPLE_RATE

DEFAULT_ROOT = Path('/mnt/nas/datasets/speech')
Interval = tuple[float, float]


@dataclass(frozen=True)
class Source:
    """A dataset plus an optional split filter (``ami:test``, ``icsi``)."""

    dataset: str
    split: str | None = None

    @classmethod
    def parse(cls, text: str) -> Source:
        """Parse ``dataset`` or ``dataset:split``."""
        dataset, _, split = text.partition(':')
        return cls(dataset, split or None)

    def __str__(self) -> str:
        """``dataset`` or ``dataset:split``."""
        return f'{self.dataset}:{self.split}' if self.split else self.dataset


@dataclass(frozen=True)
class Clip:
    """One verified single-speaker span of a source recording."""

    dataset: str
    meeting: str
    speaker: str
    audio_rel: str
    sha256: str
    start: int
    n_samples: int

    @property
    def speaker_key(self) -> str:
        """Globally unique speaker id (``dataset:participant``)."""
        return f'{self.dataset}:{self.speaker}'

    @property
    def duration_s(self) -> float:
        """Clip length in seconds."""
        return self.n_samples / SAMPLE_RATE


def read_reference(path: Path) -> list[tuple[float, float, str]]:
    """Read ``(start, end, speaker)`` triples from an RTTM file."""
    turns = []
    for line in path.read_text().splitlines():
        parts = line.split()
        if len(parts) >= 8 and parts[0] == 'SPEAKER':
            start = float(parts[3])
            turns.append((start, start + float(parts[4]), parts[7]))
    return turns


def merge_intervals(intervals: list[Interval], gap: float = 0.0) -> list[Interval]:
    """Union of intervals, bridging holes up to ``gap`` seconds."""
    out: list[list[float]] = []
    for s, e in sorted(intervals):
        if out and s <= out[-1][1] + gap:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return [(s, e) for s, e in out]


def subtract_intervals(base: list[Interval], cut: list[Interval]) -> list[Interval]:
    """Parts of the sorted, disjoint ``base`` not covered by the sorted, disjoint ``cut``."""
    out: list[Interval] = []
    for s, e in base:
        cur = s
        for cs, ce in cut:
            if ce <= cur:
                continue
            if cs >= e:
                break
            if cs > cur:
                out.append((cur, cs))
            cur = max(cur, ce)
        if cur < e:
            out.append((cur, e))
    return out


def single_speaker_intervals(
    turns: list[tuple[float, float, str]],
    guard_s: float,
    min_len_s: float,
    max_len_s: float,
    bridge_s: float = 0.25,
) -> dict[str, list[Interval]]:
    """Per speaker, intervals in which only that speaker talks (with a guard margin).

    Args:
        turns: reference ``(start, end, speaker)`` triples (overlaps between speakers allowed).
        guard_s: margin kept clear of every other speaker's annotated speech.
        min_len_s: shortest interval returned.
        max_len_s: longer intervals are cut into equal pieces no longer than this.
        bridge_s: a speaker's own pauses up to this long do not split an interval.
    """
    by_spk: dict[str, list[Interval]] = {}
    for s, e, spk in turns:
        if e > s:
            by_spk.setdefault(spk, []).append((s, e))
    own = {spk: merge_intervals(iv, bridge_s) for spk, iv in by_spk.items()}
    result: dict[str, list[Interval]] = {}
    for spk, mine in own.items():
        others = [(s - guard_s, e + guard_s) for o, iv in own.items() if o != spk for s, e in iv]
        free = subtract_intervals(mine, merge_intervals(others))
        pieces: list[Interval] = []
        for s, e in free:
            if e - s < min_len_s:
                continue
            n = math.ceil((e - s) / max_len_s)
            step = (e - s) / n
            pieces.extend((s + i * step, s + (i + 1) * step) for i in range(n))
        result[spk] = pieces
    return result


def load_catalogue(
    root: Path,
    sources: list[Source],
    guard_s: float = 0.5,
    min_len_s: float = 0.4,
    max_len_s: float = 15.0,
) -> dict[str, list[Clip]]:
    """Build ``{speaker_key: [Clip, ...]}`` for every meeting that matches ``sources``.

    Clips are ordered by (meeting, start) so selection is deterministic.
    """
    with (root / 'MANIFEST.tsv').open(newline='') as f:
        rows = list(csv.DictReader(f, delimiter='\t'))
    catalogue: dict[str, list[Clip]] = {}
    for row in sorted(rows, key=lambda r: (r['dataset'], r['meeting_id'])):
        if not any(
            row['dataset'] == s.dataset and (s.split is None or row['split'] == s.split)
            for s in sources
        ):
            continue
        turns = read_reference(root / row['reference_rttm'])
        total = int(float(row['duration_s']) * SAMPLE_RATE)
        for spk, intervals in single_speaker_intervals(
            turns, guard_s, min_len_s, max_len_s
        ).items():
            for s, e in intervals:
                start = math.ceil(s * SAMPLE_RATE)
                n = min(math.floor(e * SAMPLE_RATE), total) - start
                if n < min_len_s * SAMPLE_RATE:
                    continue
                catalogue.setdefault(f'{row["dataset"]}:{spk}', []).append(
                    Clip(
                        row['dataset'],
                        row['meeting_id'],
                        spk,
                        row['audio_path'],
                        row['sha256'],
                        start,
                        n,
                    )
                )
    return catalogue
