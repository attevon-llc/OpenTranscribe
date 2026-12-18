"""Vendor speaker to our speaker (plan section 5.3) and the clock offset between the two timelines.

The mapping is the assignment that maximises total overlap seconds, solved with
``scipy.optimize.linear_sum_assignment(cost, maximize=True)`` (scipy 1.18: rectangular matrices are
allowed, so a vendor with more participants than we found speakers leaves some unassigned). A vendor
name becomes a suggestion on our speaker when the share of the vendor speaker's speech that sits in
that speaker is at least ``PURITY_MIN``. The offset is the shift of vendor time, within +-``MAX_SHIFT_S``
on a 100 ms grid, that maximises the overlap of vendor speech with ours; above ``FLAG_SHIFT_S`` the
result is flagged.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence

import numpy as np
from scipy.optimize import linear_sum_assignment

from vendor_sim import spans as sp
from vendor_sim.spans import Span

PURITY_MIN = 0.6
GRID_S = 0.1
MAX_SHIFT_S = 5.0
FLAG_SHIFT_S = 2.0


def _overlap(a: Sequence[Span], b: Sequence[Span]) -> float:
    """Seconds two sorted, merged span lists share (two-pointer sweep)."""
    total, i, j = 0.0, 0, 0
    while i < len(a) and j < len(b):
        total += max(0.0, min(a[i][1], b[j][1]) - max(a[i][0], b[j][0]))
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return total


def overlap_matrix(
    vendor: Mapping[str, Sequence[Span]], ours: Mapping[str, Sequence[Span]]
) -> tuple[list[str], list[str], np.ndarray]:
    """``(vendor labels, our labels, seconds shared)`` with labels in sorted order."""
    rows, cols = sorted(vendor), sorted(ours)
    v = {k: sp.merge(vendor[k]) for k in rows}
    o = {k: sp.merge(ours[k]) for k in cols}
    matrix = np.array([[_overlap(v[r], o[c]) for c in cols] for r in rows], dtype=np.float64)
    return rows, cols, matrix.reshape(len(rows), len(cols))


def assign(
    vendor: Mapping[str, Sequence[Span]], ours: Mapping[str, Sequence[Span]]
) -> dict[str, dict[str, float | str | bool]]:
    """``{vendor label: {speaker, overlap_s, purity, suggest}}`` for every assigned vendor speaker."""
    rows, cols, matrix = overlap_matrix(vendor, ours)
    if matrix.size == 0:
        return {}
    picked_rows, picked_cols = linear_sum_assignment(matrix, maximize=True)
    out: dict[str, dict[str, float | str | bool]] = {}
    for r, c in zip(picked_rows, picked_cols, strict=True):
        speech = sp.length(vendor[rows[r]])
        purity = float(matrix[r, c] / speech) if speech else 0.0
        out[rows[r]] = {
            'speaker': cols[c],
            'overlap_s': float(matrix[r, c]),
            'purity': purity,
            'suggest': purity >= PURITY_MIN,
        }
    return out


def _raster(spans: Sequence[Span], n: int) -> np.ndarray:
    grid = np.zeros(n, dtype=np.float64)
    for a, b in sp.merge(spans):
        grid[max(int(round(a / GRID_S)), 0) : min(int(round(b / GRID_S)), n)] = 1.0
    return grid


def estimate_offset(vendor: Sequence[Span], ours: Sequence[Span]) -> dict[str, float | bool]:
    """The shift ``d`` (seconds) such that vendor speech moved by ``d`` best matches ours.

    ``overlap_s`` is the shared speech at that shift; ``flag`` is true above ``FLAG_SHIFT_S``.
    """
    end = max([b for _, b in [*vendor, *ours]], default=0.0) + MAX_SHIFT_S + GRID_S
    n = int(math.ceil(end / GRID_S))
    v, o = _raster(vendor, n), _raster(ours, n)
    lags = range(-int(MAX_SHIFT_S / GRID_S), int(MAX_SHIFT_S / GRID_S) + 1)
    scores = []
    for lag in lags:
        scores.append(float(v[: n - lag] @ o[lag:]) if lag >= 0 else float(v[-lag:] @ o[: n + lag]))
    best = int(np.argmax(scores))
    shift = list(lags)[best] * GRID_S
    return {
        'offset_s': round(shift, 3),
        'overlap_s': scores[best] * GRID_S,
        'flag': abs(shift) > FLAG_SHIFT_S,
    }
