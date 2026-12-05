"""The search-surface ratchet (#1076 S1): fail a change that makes search worse.

Two independent checks against a committed baseline, mirroring coverage's
``fail_under``: it fails on a regression, not on failing to improve.

* **Quality.** Per mode, the per-query nDCG@10 deltas (current minus baseline, paired
  on query id) get a seeded paired-bootstrap CI. The gate fails only when the whole CI
  is below 0, i.e. the drop is not noise.
* **Latency.** Per mode and request shape (page 1, page 5, browse), p95 may not exceed
  the baseline by more than ``P95_REGRESSION_LIMIT`` (D4 of the v0.8.0 search plan; the
  owner confirms the number).
"""

from __future__ import annotations

from typing import Any

from tests.eval.harness.significance import paired_bootstrap_ci

P95_REGRESSION_LIMIT = 0.15
GATE_MEASURE = 'nDCG@10'


def _per_query(metrics: dict[str, Any], mode: str) -> dict[str, float]:
    rows = metrics.get('modes', {}).get(mode, {}).get('per_query', [])
    return {row['query_id']: float(row['scores'][GATE_MEASURE]) for row in rows}


def quality_violations(baseline: dict[str, Any], current: dict[str, Any]) -> list[str]:
    """Modes whose nDCG@10 fell with a CI that excludes 0, or that cannot be compared."""
    problems: list[str] = []
    for mode in sorted(baseline.get('modes', {})):
        before = _per_query(baseline, mode)
        after = _per_query(current, mode)
        if set(before) != set(after):
            problems.append(
                f'{mode}: the baseline and the run score different queries '
                f'({len(before)} vs {len(after)}); regenerate the baseline on the same corpus'
            )
            continue
        if not before:
            problems.append(f'{mode}: the baseline has no scored queries')
            continue
        deltas = [after[query_id] - before[query_id] for query_id in sorted(before)]
        ci = paired_bootstrap_ci(deltas)
        if ci.ci_high < 0:
            problems.append(
                f'{mode}: {GATE_MEASURE} fell {ci.delta_mean:+.4f} '
                f'(95% CI [{ci.ci_low:+.4f}, {ci.ci_high:+.4f}] excludes 0, n={ci.n})'
            )
    return problems


def latency_violations(
    baseline: dict[str, Any], current: dict[str, Any], *, limit: float = P95_REGRESSION_LIMIT
) -> list[str]:
    """Mode/shape pairs whose p95 grew by more than ``limit``, or went unmeasured."""
    problems: list[str] = []
    for mode, shapes in sorted(baseline.get('modes', {}).items()):
        for shape, stats in sorted(shapes.items()):
            seen = current.get('modes', {}).get(mode, {}).get(shape)
            if not seen or 'p95' not in seen:
                problems.append(f'{mode}/{shape}: not measured in this run')
                continue
            allowed = stats['p95'] * (1.0 + limit)
            if seen['p95'] > allowed:
                growth = seen['p95'] / stats['p95'] - 1.0
                problems.append(
                    f'{mode}/{shape}: p95 {seen["p95"]:.1f} ms vs baseline {stats["p95"]:.1f} ms '
                    f'(+{growth:.0%}, limit +{limit:.0%})'
                )
    return problems
