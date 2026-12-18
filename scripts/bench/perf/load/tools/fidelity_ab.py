#!/usr/bin/env python3
"""Fidelity A/B gate: a fast-built dataset must load the stack like a realistic one (#1385).

    scripts/bench/perf/load/tools/fidelity_ab.py REAL_RUN_DIR FAST_RUN_DIR
        [--latency-tol 0.15] [--store-tol 0.20] [--min-requests 20]

Compares two finished load runs of the same profile and mix, one on the realistic dataset (the
reference) and one on the fast-built one (design: docs/design/multi-user-scale-test_plan.md 7.5).
Per endpoint of ``locust_stats.csv``, the p50 and p95 must agree within ``--latency-tol``
(default 15 %); per name of the sampler's ``pg``, ``pgapi``, ``pool`` and ``knn`` rows in
``samples.csv``, the mean must agree within ``--store-tol`` (default 20 %). Endpoints with fewer
than ``--min-requests`` requests in either run, and store values whose means both stay under 1,
are too small to judge and are skipped.

Exit status: 0 within tolerance, 1 a metric differs more than allowed (the builder is fixed
before fast-path results count), 2 a run directory is unusable.
"""

from __future__ import annotations

import argparse
import csv
import statistics
import sys
from collections import defaultdict
from pathlib import Path

STORE_SOURCES = ('pg', 'pgapi', 'pool', 'knn')
LATENCY_COLUMNS = ('50%', '95%')


def _rows(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        raise FileNotFoundError(f'{path} is missing')
    with path.open(newline='') as fh:
        return list(csv.DictReader(fh))


def latencies(run: Path, min_requests: int) -> dict[tuple[str, str], tuple[float, int]]:
    """``(endpoint, column) -> (milliseconds, requests)`` for every judged endpoint row."""
    out: dict[tuple[str, str], tuple[float, int]] = {}
    for row in _rows(run / 'locust_stats.csv'):
        if row['Name'] == 'Aggregated':
            continue
        count = int(float(row['Request Count'] or 0))
        for col in LATENCY_COLUMNS:
            if row.get(col) not in (None, '', 'N/A'):
                out[(f'{row["Type"]} {row["Name"]}', col)] = (float(row[col]), count)
    return {k: v for k, v in out.items() if v[1] >= min_requests}


def store_means(run: Path) -> dict[str, float]:
    """Mean of every sampler value of the store sources, keyed ``source:name``."""
    values: dict[str, list[float]] = defaultdict(list)
    for row in _rows(run / 'samples.csv'):
        if row['source'] in STORE_SOURCES:
            values[f'{row["source"]}:{row["name"]}'].append(float(row['value']))
    return {k: statistics.fmean(v) for k, v in values.items()}


def _drift(real: float, fast: float) -> float:
    """Relative difference of fast from real; infinite when real is zero and fast is not."""
    return abs(fast - real) / real if real else (0.0 if fast == 0 else float('inf'))


def compare(
    real: Path, fast: Path, latency_tol: float, store_tol: float, min_requests: int
) -> list[str]:
    """List every metric outside its tolerance as a readable line; empty means the gate holds."""
    problems: list[str] = []
    lat_real, lat_fast = latencies(real, min_requests), latencies(fast, min_requests)
    for key in sorted(lat_real.keys() & lat_fast.keys()):
        drift = _drift(lat_real[key][0], lat_fast[key][0])
        if drift > latency_tol:
            problems.append(
                f'{key[0]} {key[1]}: real {lat_real[key][0]:.0f} ms, fast {lat_fast[key][0]:.0f} ms '
                f'({drift:+.0%}, limit {latency_tol:.0%})'
            )
    st_real, st_fast = store_means(real), store_means(fast)
    for name in sorted(st_real.keys() & st_fast.keys()):
        if max(abs(st_real[name]), abs(st_fast[name])) < 1:
            continue
        drift = _drift(st_real[name], st_fast[name])
        if drift > store_tol:
            problems.append(
                f'{name}: real {st_real[name]:.2f}, fast {st_fast[name]:.2f} '
                f'({drift:+.0%}, limit {store_tol:.0%})'
            )
    return problems


def main(argv: list[str] | None = None) -> int:
    """Entry point: compare two run directories; returns the exit status."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument('real', type=Path, help='run directory on the realistic dataset')
    parser.add_argument('fast', type=Path, help='run directory on the fast-built dataset')
    parser.add_argument('--latency-tol', type=float, default=0.15)
    parser.add_argument('--store-tol', type=float, default=0.20)
    parser.add_argument('--min-requests', type=int, default=20)
    args = parser.parse_args(argv)
    try:
        problems = compare(
            args.real, args.fast, args.latency_tol, args.store_tol, args.min_requests
        )
    except (FileNotFoundError, KeyError, ValueError) as exc:
        print(f'fidelity_ab: unusable run directory: {exc}', file=sys.stderr)
        return 2
    if problems:
        print('FAIL: the fast dataset does not behave like the realistic one:')
        print('\n'.join(f'  {p}' for p in problems))
        return 1
    print('OK: every endpoint and store metric is within tolerance')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
