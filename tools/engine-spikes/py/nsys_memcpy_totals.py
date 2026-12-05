"""S12: H2D and D2H byte totals per audio hour from an Nsight Systems report.

    nsys profile --trace=cuda -o run spike-parakeet ...
    nsys stats --report cuda_gpu_mem_size_sum --format csv run.nsys-rep > memsize.csv
    python3 nsys_memcpy_totals.py --csv memsize.csv --audio-hours 0.5 --result OUT/S12-nsys.json

The CSV is `nsys stats`' `cuda_gpu_mem_size_sum` table (one row per memory operation kind, with
a `Total (MB)` and an `Operation` column). Rows other than host-to-device and device-to-host
copies are reported as `other` and not folded into either direction.
"""

from __future__ import annotations

import argparse
import csv
import io
from pathlib import Path
from typing import Any

import spike_io

MB = 1_000_000  # nsys reports decimal MB


def _column(header: list[str], prefix: str) -> int:
    for i, name in enumerate(header):
        if name.strip().lower().startswith(prefix):
            return i
    raise ValueError(f'column starting with {prefix!r} not found in {header}')


def parse_totals(csv_text: str) -> dict[str, float]:
    """Bytes per direction (`h2d`, `d2h`, `other`) from the `cuda_gpu_mem_size_sum` CSV."""
    lines = csv_text.splitlines()
    start = next((i for i, line in enumerate(lines) if 'Operation' in line), None)
    if start is None:
        raise ValueError('no header row with an Operation column')
    rows = list(csv.reader(io.StringIO('\n'.join(lines[start:]))))
    total_col, op_col = _column(rows[0], 'total'), _column(rows[0], 'operation')
    out = {'h2d': 0.0, 'd2h': 0.0, 'other': 0.0}
    for row in rows[1:]:
        if len(row) <= max(total_col, op_col) or not row[total_col].strip():
            continue
        operation = row[op_col].lower()
        size = float(row[total_col].replace(',', '')) * MB
        if 'host-to-device' in operation:
            out['h2d'] += size
        elif 'device-to-host' in operation:
            out['d2h'] += size
        else:
            out['other'] += size
    return out


def per_audio_hour(totals: dict[str, float], audio_hours: float) -> dict[str, Any]:
    """Totals divided by audio hours, in MB per audio hour, next to the plan's budgets."""
    if audio_hours <= 0:
        raise ValueError('audio_hours must be positive')
    return {
        'h2d_mb_per_audio_hour': totals['h2d'] / audio_hours / MB,
        'd2h_mb_per_audio_hour': totals['d2h'] / audio_hours / MB,
        'budget_h2d_mb_per_audio_hour': 121,
        'budget_d2h_mb_per_audio_hour_whisper': 80,
        'budget_d2h_mb_per_audio_hour_parakeet_diar': 10,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--csv', type=Path, required=True)
    parser.add_argument('--audio-hours', type=float, required=True)
    parser.add_argument('--result', type=Path, required=True)
    args = parser.parse_args()
    totals = parse_totals(args.csv.read_text())
    metrics = {'bytes': totals} | per_audio_hour(totals, args.audio_hours)
    spike_io.write_result(
        args.result,
        'S12',
        'nsys_memcpy_totals.py',
        {'csv': str(args.csv), 'audio_hours': args.audio_hours},
        metrics,
    )
    print(metrics)


if __name__ == '__main__':
    main()
