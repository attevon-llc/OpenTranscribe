"""Region-quality numbers of plan section 3.8, computed from intervals and word midpoints only.

* detection: speech the windows miss and non-speech they cover, against the union of the reference
  turns (seconds);
* V-4: reference words whose midpoint lies outside every window (missed speech);
* V-3: hypothesis words whose midpoint lies more than ``margin_s`` from any reference word (the
  hallucination proxy).

Intervals are half-open ``[start, end)``; inputs need not be sorted or disjoint.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

import numpy as np

Interval = tuple[float, float]
HALLUCINATION_MARGIN_S = 1.0


def merge(intervals: Iterable[Interval]) -> list[Interval]:
    """Sorted, disjoint union of ``intervals`` (touching intervals join)."""
    merged: list[list[float]] = []
    for start, end in sorted(intervals):
        if end <= start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(a, b) for a, b in merged]


def clip(intervals: Iterable[Interval], lo: float, hi: float) -> list[Interval]:
    """Clip intervals to the range ``lo`` to ``hi``, dropping those left empty."""
    return [(max(a, lo), min(b, hi)) for a, b in intervals if min(b, hi) > max(a, lo)]


def length(merged: Sequence[Interval]) -> float:
    """Return the total length of the merged intervals."""
    return float(sum(b - a for a, b in merged))


def intersection(a: Sequence[Interval], b: Sequence[Interval]) -> float:
    """Total length common to two merged interval lists."""
    total, i, j = 0.0, 0, 0
    while i < len(a) and j < len(b):
        lo, hi = max(a[i][0], b[j][0]), min(a[i][1], b[j][1])
        total += max(0.0, hi - lo)
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return total


def detection(
    reference: Iterable[Interval], windows: Iterable[Interval], region: Interval
) -> dict[str, float]:
    """Miss and false-alarm seconds of ``windows`` against ``reference`` speech inside ``region``."""
    lo, hi = region
    ref = merge(clip(merge(reference), lo, hi))
    cov = merge(clip(merge(windows), lo, hi))
    hit = intersection(ref, cov)
    return {
        'reference_speech_s': length(ref),
        'covered_s': length(cov),
        'miss_s': length(ref) - hit,
        'false_alarm_s': length(cov) - hit,
    }


def _inside(points: np.ndarray, merged: Sequence[Interval]) -> np.ndarray:
    if not merged:
        return np.zeros(len(points), dtype=bool)
    starts = np.array([a for a, _ in merged])
    ends = np.array([b for _, b in merged])
    idx = np.searchsorted(starts, points, side='right') - 1
    return (idx >= 0) & (points < ends[np.maximum(idx, 0)])


def missed_words(midpoints: Sequence[float], windows: Iterable[Interval]) -> int:
    """Words whose midpoint is outside every window (V-4)."""
    return int((~_inside(np.asarray(midpoints, dtype=np.float64), merge(windows))).sum())


def words_far_from(
    midpoints: Sequence[float],
    reference_words: Iterable[Interval],
    margin_s: float = HALLUCINATION_MARGIN_S,
) -> int:
    """Words whose midpoint is more than ``margin_s`` from every reference word interval (V-3)."""
    points = np.asarray(midpoints, dtype=np.float64)
    merged = merge(reference_words)
    if not merged:
        return len(points)
    starts = np.array([a for a, _ in merged])
    ends = np.array([b for _, b in merged])
    after = np.searchsorted(starts, points, side='right')  # first interval starting after the point
    before = after - 1
    gap_before = np.where(before >= 0, points - ends[np.maximum(before, 0)], np.inf)
    gap_after = np.where(
        after < len(starts), starts[np.minimum(after, len(starts) - 1)] - points, np.inf
    )
    nearest = np.maximum(np.minimum(gap_before, gap_after), 0.0)
    return int((nearest > margin_s).sum())
