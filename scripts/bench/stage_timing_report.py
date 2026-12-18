#!/usr/bin/env python3
"""Per-stage timing summary over a set of files, from the persisted stage records (#1171).

    scripts/bench/stage_timing_report.py UUID [UUID ...] [--files-from LIST.txt]
        [--backend-url URL] [--json OUT.json] [--csv OUT.csv] [--no-verify]

Reads ``GET /api/files/{uuid}/stage-timings`` (the records the pipeline persists, so it works
after the logs have rotated) for every file, then prints one row per stage: runs, failures,
median / p95 / max / total seconds and the mean realtime factor. Use it after a benchmark run
(``./opentr.sh bench``, ``scripts/bench/benchmark_e2e.py``) to see where the wall time went.

Credentials come from BENCHMARK_EMAIL / BENCHMARK_PASSWORD (as ``benchmark_e2e.py``); the URL
from ``--backend-url``, else BENCHMARK_BACKEND_URL or the resolved stack's backend port. A file
that cannot be read is reported and makes the exit status 1; no records at all exits 2.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import statistics
import sys
from pathlib import Path
from typing import Any

import requests

HEADERS = ('stage', 'runs', 'failures', 'median_s', 'p95_s', 'max_s', 'total_s', 'mean_rtf')
_PAGE = 500
_TIMEOUT_S = 30


def percentile(values: list[float], pct: float) -> float:
    """Nearest-rank percentile of a non-empty list."""
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100 * len(ordered)))
    return ordered[rank - 1]


def summarize(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per stage, in order of first start, from stage records (route wire shape)."""
    by_stage: dict[str, list[dict[str, Any]]] = {}
    for rec in sorted(records, key=lambda r: r['started_at']):
        by_stage.setdefault(rec['stage'], []).append(rec)
    rows = []
    for stage, recs in by_stage.items():
        secs = [r['duration_ms'] / 1000 for r in recs]
        rtfs = [r['rtf'] for r in recs if r.get('rtf') is not None]
        rows.append(
            {
                'stage': stage,
                'runs': len(recs),
                'failures': sum(1 for r in recs if r['outcome'] != 'success'),
                'median_s': round(statistics.median(secs), 3),
                'p95_s': round(percentile(secs, 95), 3),
                'max_s': round(max(secs), 3),
                'total_s': round(sum(secs), 3),
                'mean_rtf': round(statistics.fmean(rtfs), 2) if rtfs else None,
            }
        )
    return rows


def render(rows: list[dict[str, Any]]) -> str:
    """Fixed-width table of :func:`summarize` rows."""
    cells = [list(HEADERS)] + [['-' if r[h] is None else str(r[h]) for h in HEADERS] for r in rows]
    widths = [max(len(row[i]) for row in cells) for i in range(len(HEADERS))]
    return '\n'.join(
        '  '.join(c.rjust(w) for c, w in zip(row, widths, strict=True)) for row in cells
    )


def fetch_records(backend_url: str, token: str, file_uuid: str, verify: bool) -> list[dict]:
    """Every stage record of one file, following ``next_after`` until the list ends."""
    out: list[dict] = []
    after = None
    while True:
        params: dict[str, Any] = {'limit': _PAGE}
        if after:
            params['after'] = after
        resp = requests.get(
            f'{backend_url}/api/files/{file_uuid}/stage-timings',
            headers={'Authorization': f'Bearer {token}'},
            params=params,
            verify=verify,
            timeout=_TIMEOUT_S,
        )
        resp.raise_for_status()
        page = resp.json()
        out += page['records']
        after = page['next_after']
        if not after:
            return out


def _uuids(args: argparse.Namespace) -> list[str]:
    found = list(args.uuids)
    if args.files_from:
        lines = Path(args.files_from).read_text().splitlines()
        found += [s.strip() for s in lines if s.strip() and not s.lstrip().startswith('#')]
    return list(dict.fromkeys(found))


def main(argv: list[str] | None = None) -> int:
    """Entry point: fetch, summarize, print and export; returns the exit status."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument('uuids', nargs='*', help='file uuids')
    parser.add_argument('--files-from', help='text file with one file uuid per line')
    parser.add_argument('--backend-url', default='')
    parser.add_argument('--json', dest='json_out', help='also write the rows as JSON')
    parser.add_argument('--csv', dest='csv_out', help='also write the rows as CSV')
    parser.add_argument('--no-verify', action='store_true', help='skip TLS verification')
    args = parser.parse_args(argv)
    uuids = _uuids(args)
    if not uuids:
        parser.error('give at least one file uuid or --files-from')

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from bench_common import backend_url
    from e2e_bench.backend_api import get_auth_token

    url = args.backend_url or backend_url()
    if not url:
        print('no backend URL: pass --backend-url or set BENCHMARK_BACKEND_URL', file=sys.stderr)
        return 2
    verify = not args.no_verify
    token = get_auth_token(
        url,
        os.environ.get('BENCHMARK_EMAIL', 'admin@example.com'),
        os.environ.get('BENCHMARK_PASSWORD', 'password'),
        verify=verify,
    )
    records: list[dict] = []
    failed = 0
    for file_uuid in uuids:
        try:
            records += fetch_records(url, token, file_uuid, verify)
        except requests.RequestException as exc:  # report every unreadable file, keep going
            failed += 1
            print(f'{file_uuid}: {type(exc).__name__}: {exc}', file=sys.stderr)
    if not records:
        print('no stage records found', file=sys.stderr)
        return 2
    rows = summarize(records)
    print(f'{len(uuids) - failed} file(s), {len(records)} stage run(s)\n')
    print(render(rows))
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(rows, indent=2) + '\n')
    if args.csv_out:
        with Path(args.csv_out).open('w', newline='') as fh:
            writer = csv.DictWriter(fh, fieldnames=HEADERS)
            writer.writeheader()
            writer.writerows(rows)
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
