"""Catalogue of single-speaker clips cut from the AMI / ICSI reference annotations.

A clip is a span of one meeting where exactly one reference speaker talks: the other speakers'
annotated speech, dilated by ``guard_s`` on both sides, is subtracted from the speaker's own
speech. Positions are integer samples at 16 kHz so manifests are exact.

Corpora: AMI and ICSI, CC BY 4.0 (University of Edinburgh); layout and licence notes are in
``<root>/README.md``. Only the audio paths and sha256 values from ``<root>/MANIFEST.tsv`` are
used; nothing is ever written under ``<root>``.
"""

from __future__ import annotations

import bisect
import csv
import math
from dataclasses import dataclass, field
from pathlib import Path

from .audio import SAMPLE_RATE
from .words import WordsLoader, load_words

DEFAULT_ROOT = Path('/mnt/nas/datasets/speech')
Interval = tuple[float, float]
_EDGE_TOL_S = 0.02  # RTTM times are rounded to 1 ms; word times are not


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
    """One speech run of a single speaker, cut at word boundaries (the "core").

    ``start``/``n_samples`` delimit the core: first word start to last word end. ``pre_room``
    and ``post_room`` are the samples before and after it that are free of every speaker's
    words and of other speakers' annotated segments, so the cut point can move outward.
    """

    dataset: str
    meeting: str
    speaker: str
    audio_rel: str
    sha256: str
    start: int
    n_samples: int
    pre_room: int
    post_room: int

    @property
    def speaker_key(self) -> str:
        """Globally unique speaker id (``dataset:participant``)."""
        return f'{self.dataset}:{self.speaker}'

    @property
    def duration_s(self) -> float:
        """Core length in seconds."""
        return self.n_samples / SAMPLE_RATE


@dataclass(frozen=True)
class QuietRegion:
    """Spans of one meeting with no annotated speech (room tone), usable as a noise bed."""

    dataset: str
    meeting: str
    audio_rel: str
    sha256: str
    intervals: tuple[tuple[int, int], ...]


@dataclass
class Catalogue:
    """Clips per speaker key and quiet regions per ``(dataset, meeting)``."""

    clips: dict[str, list[Clip]] = field(default_factory=dict)
    quiet: dict[tuple[str, str], QuietRegion] = field(default_factory=dict)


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
    ends = [c[1] for c in cut]
    out: list[Interval] = []
    for s, e in base:
        cur = s
        i = bisect.bisect_right(ends, cur)
        while i < len(cut) and cut[i][0] < e:
            cs, ce = cut[i]
            if cs > cur:
                out.append((cur, cs))
            cur = max(cur, ce)
            i += 1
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


def word_runs(words: list[Interval], free: list[Interval], bridge_s: float) -> list[Interval]:
    """Runs of sorted ``words`` (bridged across pauses up to ``bridge_s``) lying inside ``free``."""
    starts = [w[0] for w in words]
    runs: list[Interval] = []
    for fs, fe in free:
        i = bisect.bisect_left(starts, fs - _EDGE_TOL_S)
        inside = []
        while i < len(words) and words[i][0] < fe:
            if words[i][1] <= fe + _EDGE_TOL_S:
                inside.append(words[i])
            i += 1
        runs.extend(merge_intervals(inside, bridge_s))
    return runs


def _room(
    core: Interval, blockers: list[Interval], limit: Interval, cap: float
) -> tuple[float, float]:
    """Free seconds before and after ``core`` (each capped at ``cap``).

    ``blockers`` is sorted and disjoint and may contain the core's own words (blockers lying inside
    the core are expected); any other blocker touching the core leaves no room.
    """
    eps = 1e-6
    starts = [b[0] for b in blockers]
    ends = [b[1] for b in blockers]
    j = bisect.bisect_right(ends, core[0] + eps)
    k = bisect.bisect_left(starts, core[1] - eps)
    if any(b[0] < core[0] - eps or b[1] > core[1] + eps for b in blockers[j:k]):
        return 0.0, 0.0
    lo = ends[j - 1] if j else limit[0]
    hi = starts[k] if k < len(starts) else limit[1]
    return min(cap, core[0] - lo), min(cap, hi - core[1])


def load_catalogue(
    root: Path,
    sources: list[Source],
    words_loader: WordsLoader = load_words,
    guard_s: float = 0.5,
    min_len_s: float = 0.4,
    max_len_s: float = 30.0,
    min_roll_s: float = 0.1,
    max_roll_s: float = 0.3,
    bridge_s: float = 0.25,
    quiet_margin_s: float = 0.5,
    quiet_min_s: float = 1.5,
) -> Catalogue:
    """Build the clip and room-tone catalogue for every meeting that matches ``sources``.

    A clip is a word-bounded run of one speaker kept at least ``guard_s`` from every other
    speaker's annotated segments. It is dropped, never shortened, unless at least
    ``min_roll_s`` of word-free, other-speaker-free audio exists on both sides (the cut point
    is later snapped inside that room, at most ``max_roll_s`` away). Meetings with no word
    timings are skipped. Clips are ordered by (meeting, start) so selection is deterministic.
    """
    with (root / 'MANIFEST.tsv').open(newline='') as f:
        rows = list(csv.DictReader(f, delimiter='\t'))
    cat = Catalogue()
    for row in sorted(rows, key=lambda r: (r['dataset'], r['meeting_id'])):
        if not any(
            row['dataset'] == s.dataset and (s.split is None or row['split'] == s.split)
            for s in sources
        ):
            continue
        turns = read_reference(root / row['reference_rttm'])
        words = words_loader(row['dataset'], row['meeting_id'], turns)
        if not words:
            continue
        total = int(float(row['duration_s']) * SAMPLE_RATE)
        horizon = (0.0, total / SAMPLE_RATE - 0.01)  # duration_s is rounded to ms
        all_words = merge_intervals([iv for w in words.values() for iv in w])
        segs: dict[str, list[Interval]] = {}
        for s, e, spk in turns:
            segs.setdefault(spk, []).append((s, e))
        free_by = single_speaker_intervals(turns, guard_s, min_len_s, 1e9, bridge_s)
        for spk, free in free_by.items():
            others = merge_intervals([iv for o, v in segs.items() if o != spk for iv in v])
            blockers = merge_intervals([*all_words, *others])
            for core in word_runs(words.get(spk, []), free, bridge_s):
                if not min_len_s <= core[1] - core[0] <= max_len_s:
                    continue
                pre, post = _room(core, blockers, horizon, max_roll_s)
                if min(pre, post) < min_roll_s:
                    continue
                start = math.ceil(core[0] * SAMPLE_RATE)
                n = math.floor(core[1] * SAMPLE_RATE) - start
                cat.clips.setdefault(f'{row["dataset"]}:{spk}', []).append(
                    Clip(
                        row['dataset'],
                        row['meeting_id'],
                        spk,
                        row['audio_path'],
                        row['sha256'],
                        start,
                        n,
                        int(pre * SAMPLE_RATE),
                        int(post * SAMPLE_RATE),
                    )
                )
        busy = merge_intervals(
            [
                (s - quiet_margin_s, e + quiet_margin_s)
                for s, e in [*all_words, *[iv for v in segs.values() for iv in v]]
            ]
        )
        quiet = [
            (math.ceil(s * SAMPLE_RATE), math.floor(e * SAMPLE_RATE))
            for s, e in subtract_intervals([horizon], busy)
            if e - s >= quiet_min_s
        ]
        if quiet:
            cat.quiet[(row['dataset'], row['meeting_id'])] = QuietRegion(
                row['dataset'], row['meeting_id'], row['audio_path'], row['sha256'], tuple(quiet)
            )
    return cat
