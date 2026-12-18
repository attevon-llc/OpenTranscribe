#!/usr/bin/env python3
r"""Jobs at chosen concurrency against a running ``ot-engine serve``, with the engine's own metrics.

Run it with the backend venv's interpreter (it imports the app's engine client, like
``engine_baseline3.py``, whose request builder and VRAM sampler it reuses).

    engine_concurrency_probe.py --grpc 127.0.0.1:18721 --http http://127.0.0.1:18720 \\
        --secret-file F --gpu 1 --engine-pid PID \\
        --audio ES2004a=/scratch/a.wav --audio IS1009a=/scratch/b.wav \\
        --group solo=ES2004a --group c2=ES2004a,IS1009a --out run.json

Each ``--group NAME=ID,ID,...`` is one cell: its jobs are submitted at the same moment, once
each, and the cell ends when the last result is in. The engine's ``/metrics`` is read before and
after a cell, so a cell's histograms are differences. The run file records, per cell, the host
load average at both ends (the host is shared, so a wall time without it is not comparable), each
job's wall and its ``JobResult.stage_timings.seconds``, the metric differences (stage, model
queue and compute seconds by phase, model requests, admission rejections, VRAM overruns), the
lease error gauges, and the peak device memory of the engine process, sampled every 0.25 s.
A job the engine refuses or fails is recorded with its error, not raised: refusals are data.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import threading
import time
from http.client import HTTPConnection, HTTPSConnection
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from engine_baseline3 import VramPeak, _app, _request

# Series kept in a run file: the histogram sums and counts and counters whose deltas answer
# "where did the time go", and the gauges that say what the card was holding.
_DELTA = re.compile(
    r'^(ot_engine_(?:stage_seconds_(?:sum|count)|model_queue_seconds_(?:sum|count)'
    r'|model_compute_seconds_(?:sum|count)|model_request_total|admission_rejections_total'
    r'|vram_overrun_total|jobs_total|model_inference_count_total|model_exec_count_total'
    r'|model_batch_size_(?:sum|count)))(\{[^}]*\})?\s+(\S+)$'
)
_GAUGE = re.compile(
    r'^(ot_engine_(?:vram_lease_error_bytes|vram_bytes|model_loaded|gpu_memory_used_bytes))'
    r'(\{[^}]*\})?\s+(\S+)$'
)


def scrape(base: str, secret: str) -> str:
    """Return the engine's Prometheus text."""
    url = urlsplit(base)
    if url.scheme not in ('http', 'https'):
        raise ValueError(f'engine base URL must be http or https, got {base!r}')
    connect = HTTPSConnection if url.scheme == 'https' else HTTPConnection
    conn = connect(url.netloc, timeout=15)
    try:
        conn.request(
            'GET', f'{url.path.rstrip("/")}/metrics', headers={'authorization': f'Bearer {secret}'}
        )
        resp = conn.getresponse()
        if resp.status >= 400:
            raise RuntimeError(f'engine /metrics returned HTTP {resp.status}')
        return resp.read().decode()
    finally:
        conn.close()


def parse(text: str, pattern: re.Pattern[str]) -> dict[str, float]:
    """Pick the series `pattern` matches, keyed ``name{labels}``."""
    out: dict[str, float] = {}
    for line in text.splitlines():
        m = pattern.match(line)
        if m:
            out[m.group(1) + (m.group(2) or '')] = float(m.group(3))
    return out


def deltas(before: dict[str, float], after: dict[str, float]) -> dict[str, float]:
    """Series that moved between two scrapes, with how much."""
    moved = {k: round(v - before.get(k, 0.0), 6) for k, v in after.items()}
    return {k: v for k, v in moved.items() if v != 0.0}


def _job(
    client: Any, features: frozenset[str], rid: str, path: str, ask: argparse.Namespace
) -> dict[str, Any]:
    from app.engine_client.errors import EngineError

    started = time.perf_counter()
    try:
        request = _request(features, path, ask.family, ask.model, False)
        result = None
        for event in client.submit(request, timeout_s=ask.job_timeout_s):
            if event.HasField('result'):
                result = event.result
        if result is None:
            return {'id': rid, 'error': 'the stream ended without a result'}
    except EngineError as exc:
        return {'id': rid, 'error': f'{type(exc).__name__}: {exc}'[:500]}
    timings = result.stage_timings
    return {
        'id': rid,
        'wall_s': time.perf_counter() - started,
        'audio_s': result.audio_duration_s,
        'stage_s': dict(timings.seconds),
        'asr_model': result.provenance.asr_model,
        'speakers': len({r.speaker for r in result.diarize_records}),
        'diarize_records': len(result.diarize_records),
    }


def run_cell(
    name: str, ids: list[str], files: dict[str, str], client: Any, features: frozenset[str], a: Any
) -> dict[str, Any]:
    """Submit one cell's jobs together; return its record."""
    before_text = scrape(a.http, a.secret)
    load_before = os.getloadavg()
    vram = VramPeak(a.gpu, a.engine_pid)
    vram.start()
    jobs: list[dict[str, Any]] = [{} for _ in ids]

    def one(i: int, rid: str) -> None:
        jobs[i] = _job(client, features, rid, files[rid], a)

    started = time.perf_counter()
    threads = [threading.Thread(target=one, args=(i, rid)) for i, rid in enumerate(ids)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wall = time.perf_counter() - started
    peak = vram.stop()
    after_text = scrape(a.http, a.secret)
    return {
        'cell': name,
        'ids': ids,
        'wall_s': wall,
        'peak_vram_mib': peak,
        'load_avg_before': load_before,
        'load_avg_after': os.getloadavg(),
        'jobs': jobs,
        'metric_deltas': deltas(parse(before_text, _DELTA), parse(after_text, _DELTA)),
        'gauges_after': parse(after_text, _GAUGE),
    }


def main(argv: list[str] | None = None) -> int:
    """Run the cells in order and write the run file."""
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument('--grpc', required=True)
    ap.add_argument('--http', required=True, help='the engine HTTP base URL (for /metrics)')
    ap.add_argument('--secret-file', type=Path, required=True)
    ap.add_argument('--gpu', type=int, required=True)
    ap.add_argument('--engine-pid', type=int, required=True)
    ap.add_argument('--audio', action='append', required=True, help='<id>=<scratch path>')
    ap.add_argument('--group', action='append', required=True, help='<cell>=<id>,<id>,...')
    ap.add_argument(
        '--family', choices=('whisper', 'auto', 'parakeet', 'external'), default='whisper'
    )
    ap.add_argument('--model', default=None)
    ap.add_argument('--job-timeout-s', type=float, default=3600.0)
    ap.add_argument('--repeat', type=int, default=1, help='run the whole group list this often')
    ap.add_argument('--out', type=Path, required=True)
    a = ap.parse_args(argv)
    _app()
    from app.engine_client.client import EngineClient

    a.secret = a.secret_file.read_text().strip()
    client = EngineClient(a.grpc, headers=lambda: {'authorization': f'Bearer {a.secret}'})
    features = client.capacity()
    files = dict(item.split('=', 1) for item in a.audio)
    cells = []
    for group in a.group:
        name, _, ids = group.partition('=')
        unknown = [i for i in ids.split(',') if i not in files]
        if unknown:
            raise SystemExit(f'--group {name}: no --audio for {unknown}')
        cells.append((name, ids.split(',')))
    record: dict[str, Any] = {'features': sorted(features), 'cells': []}
    for rep in range(a.repeat):
        for name, ids in cells:
            cell = run_cell(name, ids, files, client, features, a)
            cell['repeat'] = rep
            record['cells'].append(cell)
            print(json.dumps({k: cell[k] for k in ('cell', 'wall_s', 'peak_vram_mib')}), flush=True)
    a.out.write_text(json.dumps(record, indent=1) + '\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
