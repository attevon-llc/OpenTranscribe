"""Absolute p95 budgets for ``--surface search`` (#1076 SQ-E).

The relative ratchet in :mod:`rag_bench.search_gate` only stops a slice getting slower than
the committed baseline; it cannot say a baseline is already too slow. A budget file names the
ceiling in milliseconds. ``modes`` budgets mode/shape pairs, ``shapes`` budgets mode-less
shapes (facets, suggest, ...). A budgeted shape the run did not measure is a violation, so
dropping a shape cannot pass the gate.
"""

from __future__ import annotations

from typing import Any


def _check(label: str, budget: dict[str, Any], seen: dict[str, Any] | None) -> str | None:
    if not seen or 'p95' not in seen:
        return f'{label}: not measured in this run'
    if seen['p95'] > budget['p95']:
        return f'{label}: p95 {seen["p95"]:.1f} ms exceeds the {budget["p95"]:.1f} ms budget'
    return None


def slo_violations(budgets: dict[str, Any], latency: dict[str, Any]) -> list[str]:
    """Budgeted shapes whose p95 is over budget, or that this run did not measure."""
    found: list[str | None] = []
    for mode, shapes in sorted(budgets.get('modes', {}).items()):
        for shape, budget in sorted(shapes.items()):
            seen = latency.get('modes', {}).get(mode, {}).get(shape)
            found.append(_check(f'{mode}/{shape}', budget, seen))
    for shape, budget in sorted(budgets.get('shapes', {}).items()):
        found.append(_check(shape, budget, latency.get('shapes', {}).get(shape)))
    return [problem for problem in found if problem]
