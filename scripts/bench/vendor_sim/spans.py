"""Interval arithmetic on ``(start, end)`` seconds: merge, subtract, clamp, length."""

from __future__ import annotations

from collections.abc import Iterable

Span = tuple[float, float]
MS = 3  # label resolution: times are rounded to milliseconds, like the RTTM they come from


def rnd(value: float) -> float:
    """Round `value` to the label resolution, with no negative zero."""
    return round(value, MS) + 0.0  # + 0.0 turns -0.0 into 0.0


def merge(spans: Iterable[Span], gap: float = 0.0) -> list[Span]:
    """Sorted spans, any two closer than (or touching within) ``gap`` seconds joined."""
    merged: list[Span] = []
    for start, end in sorted(spans):
        if end <= start:
            continue
        if merged and start - merged[-1][1] <= gap:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def subtract(spans: Iterable[Span], removed: Iterable[Span]) -> list[Span]:
    """The parts of ``spans`` that no span of ``removed`` covers."""
    cuts = merge(removed)
    out: list[Span] = []
    for start, end in merge(spans):
        cursor = start
        for cut_start, cut_end in cuts:
            if cut_end <= cursor:
                continue
            if cut_start >= end:
                break
            if cut_start > cursor:
                out.append((cursor, cut_start))
            cursor = max(cursor, cut_end)
        if cursor < end:
            out.append((cursor, end))
    return [(rnd(a), rnd(b)) for a, b in out if b > a]


def clamp(spans: Iterable[Span], lo: float, hi: float) -> list[Span]:
    """Spans cut to ``[lo, hi]``; a span left empty disappears."""
    return [(max(a, lo), min(b, hi)) for a, b in spans if min(b, hi) > max(a, lo)]


def length(spans: Iterable[Span]) -> float:
    """Return the total seconds the merged spans cover."""
    return sum(b - a for a, b in merge(spans))
