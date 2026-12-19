"""``ot-parity-score/v1``: the one output format of both scorers.

::

    {"schema": "ot-parity-score/v1", "kind": "asr" | "diar", "system": "...", "n_recordings": 16,
     "aggregate": {"<metric>": {"value": 0.0412, "n": 98321, ...}, ...},
     "recordings": {"ES2004a": {"<metric>": {...}}},
     "regions": {"ES2004a": [0.0, 1049.2]},
     "options": {"ref_turns": "words"}}      # only when a scorer option is not at its default

``aggregate`` is pooled over every word, error or second (never a mean of per-recording
rates), so a long meeting weighs what it should. A gate addresses a number as
``aggregate.<metric>.value``. Every metric carries ``value`` and ``n`` (its denominator); timing
metrics add ``timed_coverage``. Rates and fractions are in ``[0, 1]`` and times are in seconds, so
``max_delta_abs`` thresholds read directly: +0.5 pt WER is ``0.005``, +20 ms is ``0.020``.

Output is canonical (sorted keys, floats rounded to 6 dp, no timestamps or host paths), so the same
inputs give byte-identical files.
"""

from __future__ import annotations

import json
import statistics
from typing import Any, cast

from parity.schema import SCORE_SCHEMA

DECIMALS = 6


def metric(
    value: float | None, n: float, **extra: float | int | None
) -> dict[str, float | int | None]:
    """One metric object: ``value`` (``None`` when ``n`` is 0), its denominator ``n``, extras."""
    return {'value': value, 'n': n, **extra}


def percentile(values: list[float], pct: int) -> float | None:
    """Linear-interpolation percentile (numpy's default ``linear``; stdlib ``inclusive`` method)."""
    if not values:
        return None
    if len(values) == 1:
        return values[0]
    cuts = statistics.quantiles(values, n=100, method='inclusive')
    return cuts[pct - 1]


def median(values: list[float]) -> float | None:
    """Return the median of ``values``, or ``None`` when empty."""
    return statistics.median(values) if values else None


def _rounded(obj: Any) -> Any:
    if isinstance(obj, float):
        return round(obj, DECIMALS) + 0.0  # + 0.0 turns -0.0 into 0.0
    if isinstance(obj, dict):
        return {k: _rounded(v) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [_rounded(v) for v in obj]
    return obj


def score_document(
    kind: str,
    system: str,
    aggregate: dict[str, Any],
    recordings: dict[str, dict[str, Any]],
    regions: dict[str, tuple[float, float]],
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """``options`` records a non-default scorer choice (``ref_turns``, ``normalizer``); omitted otherwise."""
    return cast(
        dict[str, Any],
        _rounded(
            {
                **({'options': options} if options else {}),
                'schema': SCORE_SCHEMA,
                'kind': kind,
                'system': system,
                'n_recordings': len(recordings),
                'aggregate': aggregate,
                'recordings': recordings,
                'regions': regions,
            }
        ),
    )


def dumps(doc: dict[str, Any]) -> str:
    """Serialise a report document as stable, sorted, indented JSON with a trailing newline."""
    return json.dumps(doc, sort_keys=True, indent=2, ensure_ascii=False) + '\n'
