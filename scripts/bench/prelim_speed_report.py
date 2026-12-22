#!/usr/bin/env python3
"""Turn one ``engine_baseline3.py run`` directory into a speed report and a ledger row.

The report is a markdown table (solo and concurrent wall, times real time, peak VRAM, host load);
the ledger (``--ledger``) keeps one tab-separated row per run, so a speed change shows against
the commit that made it.
"""

from __future__ import annotations

import argparse
import json
import sys
import wave
from pathlib import Path

LEDGER_HEADER = (
    'date\tlabel\tcommit\tfiles\taudio_s\tsolo_wall_s\tsolo_xrt\tconcurrent_wall_s\tconcurrent_xrt\t'
    'peak_vram_mib\tload_start\tload_end\n'
)


def audio_seconds(path: Path) -> float:
    """Length of a PCM wav in seconds, from its header."""
    with wave.open(str(path), 'rb') as w:
        return w.getnframes() / float(w.getframerate())


def summarise(run_json: dict, durations: dict[str, float]) -> dict:
    """Walls and times-real-time for the solo and concurrent passes of one run."""
    audio = sum(durations.values())
    out: dict = {'audio_s': audio, 'peak_vram_mib': run_json.get('peak_vram_mib')}
    for mode in ('solo', 'concurrent'):
        block = run_json['modes'][mode]
        total = float(block['total_wall_s'])
        out[mode] = {
            'total_wall_s': total,
            'xrt': audio / total if total else 0.0,
            'failed': block.get('failed') or {},
            'walls_s': block['walls_s'],
        }
    return out


def floor_message(summary: dict, min_xrt: float) -> str | None:
    """Why the solo pass is below the floor (times real time), or None when it holds."""
    if min_xrt <= 0:
        return None
    solo = summary['solo']
    if solo['failed']:
        return f'solo pass had failed files, so no speed was measured (floor {min_xrt:g}x)'
    if solo['xrt'] < min_xrt:
        return f'solo speed {solo["xrt"]:.0f}x real time is below the floor of {min_xrt:g}x'
    return None


def render(summary: dict, durations: dict[str, float], meta: dict) -> str:
    """Markdown report of one run."""
    lines = [
        f'# Preliminary speed {meta["date"]} ({meta["label"]})',
        '',
        f'Commit {meta["commit"]}, {len(durations)} files, {summary["audio_s"] / 3600:.3f} h of audio, '
        f'host load {meta["load_start"]} at start and {meta["load_end"]} at end, '
        f'engine peak VRAM {summary["peak_vram_mib"]} MiB.',
        '',
        '| pass | total wall s | x real time | failed |',
        '|---|---|---|---|',
    ]
    for mode in ('solo', 'concurrent'):
        s = summary[mode]
        lines.append(f'| {mode} | {s["total_wall_s"]:.1f} | {s["xrt"]:.0f} | {len(s["failed"])} |')
    lines += ['', '| file | audio s | solo wall s | solo x real time |', '|---|---|---|---|']
    for rec, secs in durations.items():
        wall = summary['solo']['walls_s'][rec]
        lines.append(f'| {rec} | {secs:.0f} | {wall:.2f} | {secs / wall:.0f} |')
    return '\n'.join(lines) + '\n'


def ledger_row(summary: dict, meta: dict, files: int) -> str:
    """One tab-separated ledger line for the run."""
    s, c = summary['solo'], summary['concurrent']
    fields = [
        meta['date'],
        meta['label'],
        meta['commit'],
        str(files),
        f'{summary["audio_s"]:.0f}',
        f'{s["total_wall_s"]:.1f}',
        f'{s["xrt"]:.0f}',
        f'{c["total_wall_s"]:.1f}',
        f'{c["xrt"]:.0f}',
        str(summary['peak_vram_mib']),
        meta['load_start'],
        meta['load_end'],
    ]
    return '\t'.join(fields) + '\n'


def main() -> int:
    """Write the report and ledger row for one run; exit 1 when any pass had a failed file, 5 below the floor."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--run-dir', required=True, type=Path)
    ap.add_argument('--audio', action='append', required=True, help='ID=path/to/file.wav')
    ap.add_argument('--label', required=True)
    ap.add_argument('--commit', required=True)
    ap.add_argument('--date', required=True)
    ap.add_argument('--load-start', required=True)
    ap.add_argument('--load-end', required=True)
    ap.add_argument('--report', required=True, type=Path)
    ap.add_argument('--ledger', required=True, type=Path)
    ap.add_argument('--min-xrt', type=float, default=0.0, help='exit 5 when solo xrt is below this')
    a = ap.parse_args()
    durations = {}
    for item in a.audio:
        rec, _, path = item.partition('=')
        durations[rec] = audio_seconds(Path(path))
    summary = summarise(json.loads((a.run_dir / 'run.json').read_text()), durations)
    meta = {k: getattr(a, k) for k in ('label', 'commit', 'date', 'load_start', 'load_end')}
    a.report.parent.mkdir(parents=True, exist_ok=True)
    a.report.write_text(render(summary, durations, meta))
    if not a.ledger.exists():
        a.ledger.write_text(LEDGER_HEADER)
    with a.ledger.open('a') as f:
        f.write(ledger_row(summary, meta, len(durations)))
    print(a.report.read_text())
    failed = [m for m in ('solo', 'concurrent') if summary[m]['failed']]
    if failed:
        return 1
    below = floor_message(summary, a.min_xrt)
    if below:
        print(f'NOT MEASURED (speed regression): {below}', file=sys.stderr)
        return 5
    return 0


if __name__ == '__main__':
    sys.exit(main())
