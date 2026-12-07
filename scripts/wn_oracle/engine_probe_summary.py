#!/usr/bin/env python3
r"""Summarise a run of ``engine_concurrency_probe.py`` and the engine log it ran beside.

    engine_probe_summary.py RUN_DIR [--out summary.json]

``RUN_DIR`` holds ``probe.json`` and ``engine.log`` (the engine started with
``RUST_LOG=info,speakrs::timing=trace``, whose ``speakrs::timing`` lines say where a diarization's
time went inside the pipeline). Per cell the summary gives the wall, the peak device memory, the
host load, each job's ``stage_timings``, the engine's own model-compute and queue seconds, and the
speakrs sub-stages summed over the cell's files:

- ``embed_ms``, ``recv_wait_ms``, ``decode_ms``: the embedding worker's time, the time it waited
  for the segmentation worker (segmentation that the embedding did not hide), and the filterbank
  preparation; ``inference_ms`` is the whole concurrent segmentation-plus-embedding wall.
- ``ahc_ms``, ``plda_ms``, ``vbx_ms``, ``assignment_ms``: clustering on the CPU pool.

A speakrs line belongs to the cell of the latest ``Concurrent seg+emb complete`` line before it;
those lines are counted off against the cell sizes, the first one (the model's load-time warm-up
call) is skipped. It also lists the engine log's distinct WARN and ERROR messages, which is where
a VRAM refusal shows.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any

_SUMS = {
    'Multi-mask embedding timing': (
        ('embed_ms', 'embed_ms'),
        ('recv_wait_ms', 'recv_wait_ms'),
        ('decode_ms', 'decode_ms'),
        ('chunks', 'chunks'),
    ),
    'Concurrent seg+emb complete': (('inference_ms', 'inference_ms'),),
    'AHC total timing': (('ahc_us', 'ahc_ms'),),
    'PLDA timing': (('plda_us', 'plda_ms'),),
    'VBx total timing': (('vbx_total_us', 'vbx_ms'),),
    'Assignment timing': (('assignment_us', 'assignment_ms'),),
}


def _scale(key: str, value: Any) -> float:
    return float(value) / 1000.0 if key.endswith('_us') else float(value)


def read_log(path: Path) -> tuple[list[dict[str, Any]], Counter[str]]:
    """Return the engine's speakrs timing events in order, and a count of WARN/ERROR messages."""
    events: list[dict[str, Any]] = []
    problems: Counter[str] = Counter()
    for line in path.read_text().splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        fields = rec.get('fields', {})
        if rec.get('level') in ('WARN', 'ERROR'):
            problems[
                f'{rec["level"]} {rec.get("target", "")}: {fields.get("message", "")}'[:300]
            ] += 1
        if rec.get('target') == 'speakrs::timing' and fields.get('message') in _SUMS:
            events.append(fields)
    return events, problems


def split_cells(events: list[dict[str, Any]], sizes: list[int]) -> list[list[dict[str, Any]]]:
    """Group events by cell, counting `Concurrent seg+emb complete` lines off against `sizes`.

    A file's ``Multi-mask embedding timing`` line is logged just before its seg+emb line, so it
    is held until that line arrives; clustering lines follow the cell of the latest one.
    """
    cells: list[list[dict[str, Any]]] = [[] for _ in sizes]
    held: list[dict[str, Any]] = []
    seen = -1  # the load-time warm-up call is the first seg+emb line
    current = -1
    for ev in events:
        message = ev['message']
        if message == 'Multi-mask embedding timing':
            held.append(ev)
        elif message == 'Concurrent seg+emb complete':
            seen += 1
            if seen == 0:
                held.clear()
                continue
            running = 0
            for index, size in enumerate(sizes):
                running += size
                if seen <= running:
                    current = index
                    break
            else:
                current = len(sizes) - 1
            cells[current].extend([*held, ev])
            held.clear()
        elif current >= 0:
            cells[current].append(ev)
    return cells


def sub_stages(events: list[dict[str, Any]]) -> dict[str, float]:
    """Sum the sub-stage fields of one cell's events."""
    out: dict[str, float] = {}
    for ev in events:
        for src, dst in _SUMS[ev['message']]:
            if src in ev:
                out[dst] = out.get(dst, 0.0) + _scale(src, ev[src])
    return {k: round(v, 1) for k, v in out.items()}


def _metric(deltas: dict[str, float], name: str, **labels: str) -> float:
    total = 0.0
    for key, value in deltas.items():
        if key.startswith(name + '{') and all(f'{k}="{v}"' in key for k, v in labels.items()):
            total += value
    return round(total, 3)


def summarise(run_dir: Path) -> dict[str, Any]:
    """Build the summary of one run directory."""
    probe = json.loads((run_dir / 'probe.json').read_text())
    events, problems = read_log(run_dir / 'engine.log')
    grouped = split_cells(events, [len(c['ids']) for c in probe['cells']])
    cells = []
    for cell, evs in zip(probe['cells'], grouped, strict=True):
        deltas = cell['metric_deltas']
        jobs = []
        for job in cell['jobs']:
            stage = job.get('stage_s', {})
            diar, asr = stage.get('diarization'), stage.get('asr')
            jobs.append(
                {
                    'id': job['id'],
                    'wall_s': round(job['wall_s'], 1) if 'wall_s' in job else None,
                    'audio_s': job.get('audio_s'),
                    'stage_s': {k: round(v, 2) for k, v in stage.items() if isinstance(v, float)},
                    'diarization_over_asr': round(diar / asr, 2) if diar and asr else None,
                    'error': job.get('error'),
                }
            )
        cells.append(
            {
                'cell': cell['cell'],
                'repeat': cell.get('repeat', 0),
                'wall_s': round(cell['wall_s'], 1),
                'peak_vram_mib': cell['peak_vram_mib'],
                'load_avg_1m_before_after': [
                    round(cell['load_avg_before'][0], 1),
                    round(cell['load_avg_after'][0], 1),
                ],
                'jobs': jobs,
                'speakrs_sub_stages': sub_stages(evs),
                'engine_s': {
                    'diarize_infer': _metric(
                        deltas, 'ot_engine_model_compute_seconds_sum', op='diarize', phase='infer'
                    ),
                    'diarize_cluster': _metric(
                        deltas, 'ot_engine_model_compute_seconds_sum', op='diarize', phase='output'
                    ),
                    'diarize_queue': _metric(
                        deltas, 'ot_engine_model_queue_seconds_sum', model='speakrs-community1'
                    ),
                    'assemble_stage': _metric(
                        deltas, 'ot_engine_stage_seconds_sum', stage='assemble'
                    ),
                },
                'admission_rejections': _metric(deltas, 'ot_engine_admission_rejections_total'),
                'vram_overruns': _metric(deltas, 'ot_engine_vram_overrun_total'),
            }
        )
    last = probe['cells'][-1]['gauges_after'] if probe['cells'] else {}
    return {
        'cells': cells,
        'lease_error_bytes': {
            k: v for k, v in last.items() if k.startswith('ot_engine_vram_lease_error_bytes')
        },
        'models_loaded_at_end': sorted(
            k for k, v in last.items() if k.startswith('ot_engine_model_loaded') and v
        ),
        'engine_log_warn_error': dict(problems.most_common(20)),
    }


def main(argv: list[str] | None = None) -> int:
    """Write and print the summary."""
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument('run_dir', type=Path)
    ap.add_argument('--out', type=Path, default=None)
    a = ap.parse_args(argv)
    text = json.dumps(summarise(a.run_dir), indent=1) + '\n'
    (a.out or a.run_dir / 'summary.json').write_text(text)
    print(text)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
