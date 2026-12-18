"""Numbers of a soak window computed from the app's pipeline timing rows (``soak_db`` shape)."""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from typing import Any

HOUR_MS = 3_600_000


def pct(values: Iterable[float], q: float) -> float | None:
    """The ``q`` (0-100) percentile by linear interpolation; ``None`` for no values."""
    ordered = sorted(values)
    if not ordered:
        return None
    pos = (len(ordered) - 1) * q / 100
    lo, hi = math.floor(pos), math.ceil(pos)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def done_ms(row: dict[str, Any]) -> float:
    """When a task ended: the completion marker, else the row's creation (the flush)."""
    return float(row['completion_ms'] or row['created_ms'])


def succeeded(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Timing rows of tasks that did not end in a pipeline error."""
    return [r for r in rows if r['error_ms'] is None]


def end_to_end_s(row: dict[str, Any]) -> float | None:
    """Upload (or discovery) to done, from the media row's upload time."""
    if row['upload_ms'] is None:
        return None
    seconds = (done_ms(row) - row['upload_ms']) / 1000
    return seconds if seconds >= 0 else None


def _seconds(value: float | None) -> float | None:
    return None if value is None else value / 1000


def _spread(values: list[float]) -> dict[str, float | None]:
    return {'p50': pct(values, 50), 'p95': pct(values, 95), 'max': max(values, default=None)}


def latency(rows: Sequence[dict[str, Any]]) -> dict[str, dict[str, float | None]]:
    """p50/p95/max of end-to-end, user-perceived and fully-indexed seconds."""
    picks = {
        'end_to_end': [end_to_end_s(r) for r in rows],
        'perceived': [_seconds(r['perceived_ms']) for r in rows],
        'indexed': [_seconds(r['indexed_ms']) for r in rows],
    }
    return {k: _spread([v for v in vs if v is not None]) for k, vs in picks.items()}


def audio_seconds(rows: Sequence[dict[str, Any]], lo_ms: float, hi_ms: float) -> float:
    """Audio of the successful tasks that ended in ``[lo_ms, hi_ms)``."""
    return sum(float(r['audio_s'] or 0) for r in succeeded(rows) if lo_ms <= done_ms(r) < hi_ms)


def per_hour(data: dict[str, Any]) -> list[dict[str, Any]]:
    """One entry per hour of the window: files, failures, audio hours and latency spreads."""
    lo, hi = data['window_ms']
    hours = max(1, math.ceil((hi - lo) / HOUR_MS))
    buckets: list[list[dict[str, Any]]] = [[] for _ in range(hours)]
    for r in data['timing']:
        buckets[min(max(int((done_ms(r) - lo) // HOUR_MS), 0), hours - 1)].append(r)
    out = []
    for h, rows in enumerate(buckets):
        ok = succeeded(rows)
        out.append(
            {
                'hour': h + 1,
                'files': len(ok),
                'failed': len(rows) - len(ok),
                'audio_h': round(sum(float(r['audio_s'] or 0) for r in ok) / 3600, 2),
                **latency(ok),
            }
        )
    return out


def stage_rtf(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Per stage: runs, failures, and p50/p95 of ``audio_seconds / (duration_ms / 1000)``."""
    by_stage: dict[str, list[dict[str, Any]]] = {}
    for s in data['stages']:
        by_stage.setdefault(f'{s["stage"]} ({s["source"]})', []).append(s)
    out: dict[str, dict[str, Any]] = {}
    for name, runs in sorted(by_stage.items()):
        ok = [r for r in runs if r['outcome'] == 'success']
        rtf = [
            r['audio_s'] / (r['duration_ms'] / 1000)
            for r in ok
            if r['audio_s'] and r['duration_ms'] and r['duration_ms'] > 0
        ]
        out[name] = {
            'runs': len(runs),
            'failed': len(runs) - len(ok),
            'rtf_n': len(rtf),
            'p50': pct(rtf, 50),
            'p95': pct(rtf, 95),
        }
    return out
