"""One labelled run through the API: upload meetings, wait, read back what the stack did."""

from __future__ import annotations

import json
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import client, metrics, results
from .target import AppTarget

POLL_S = 3.0


def write_hyp(out: Path, label: str, rid: str, job: dict[str, Any], words: list) -> None:
    """One ``ot-parity-hyp/v1`` document of a finished job under ``<out>/runs/<label>/hyp``."""
    doc = {
        'schema': 'ot-parity-hyp/v1',
        'recording_id': rid,
        'system': 'ot-app',
        'system_meta': {
            'label': label,
            'asr_model': job.get('asr_model'),
            'whisper_model': job.get('whisper_model'),
        },
        'duration_s': float(job['duration']) if job.get('duration') else None,
        'turns': [],
        'words': words,
    }
    folder = out / 'runs' / label / 'hyp'
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f'{rid}.json').write_text(json.dumps(doc))


def finish_jobs(
    target: AppTarget, token: str, out: Path, label: str, jobs: dict[str, dict]
) -> None:
    """Hypothesis, stage timings and real-time factors of every completed job (in place)."""
    for rid, job in jobs.items():
        if job.get('status') != 'completed':
            continue
        words, timed = results.words_from_segments(client.segments(target, job['id']))
        write_hyp(out, label, rid, job, words)
        job.update({'hyp_words': len(words), 'hyp_words_timed': timed})
        job.update(results.derive_times(job, client.stage_timings(target, token, job['fid'])))


def upload_run(
    target: AppTarget,
    out: Path,
    label: str,
    model: str,
    rids: list[str],
    root: Path,
    gpu: int,
    deadline_s: int,
    name_prefix: str = 'run',
) -> dict[str, Any]:
    """Upload ``rids`` with an optional per-file model (``-`` = none), wait, and write ``run.json``."""
    run = out / 'runs' / label
    run.mkdir(parents=True, exist_ok=True)
    rows = {r['meeting_id']: r for r in client.manifest_rows(root) if r['dataset'] == 'ami'}
    token, _csrf = client.login(target)
    sampler = metrics.Sampler(run / 'vram.tsv', gpu, target.engine_container)
    sampler.start()
    t0 = time.time()
    before = metrics.healthz(target.engine_container)
    (run / 'healthz-before.json').write_text(json.dumps(before, indent=1))
    jobs: dict[str, dict[str, Any]] = {}
    for rid in rids:
        path = root / rows[rid]['audio_path']
        submitted = metrics.now()
        fid, info = client.upload_one(
            target,
            token,
            path,
            f'{name_prefix}-{label}-{path.name}',
            None if model == '-' else model,
        )
        jobs[rid] = {'fid': fid, 'submitted': submitted, **info}
        print(rid, fid, info, flush=True)
    pending = {r for r, j in jobs.items() if j['fid']}
    wait = threading.Event()
    while pending and time.time() - t0 < deadline_s:
        for rid in sorted(pending):
            row = client.file_row(target, jobs[rid]['fid'])
            if row.get('status') in results.TERMINAL:
                jobs[rid].update(row)
                pending.discard(rid)
                print(rid, row.get('status'), metrics.now(), flush=True)
        if pending:
            wait.wait(POLL_S)
    for rid in pending:
        jobs[rid].update(client.file_row(target, jobs[rid]['fid']))
        jobs[rid]['timed_out'] = True
    peak = sampler.finish()
    after = metrics.healthz(target.engine_container)
    (run / 'healthz-after.json').write_text(json.dumps(after, indent=1))
    finish_jobs(target, token, out, label, jobs)
    summary = {
        'label': label,
        'model': model,
        'start': datetime.fromtimestamp(t0, UTC).isoformat(),
        'end': metrics.now(),
        'peak_vram_mib': peak,
        'loaded_before': metrics.resident(before),
        'loaded_after': metrics.resident(after),
        'jobs': jobs,
    }
    (run / 'run.json').write_text(json.dumps(summary, indent=1, default=str))
    return summary


def idle_run(target: AppTarget, out: Path, label: str, seconds: int, gpu: int) -> int:
    """Sample card memory and ``/healthz`` for ``seconds`` with no load; returns the peak MiB."""
    run = out / 'runs' / label
    run.mkdir(parents=True, exist_ok=True)
    sampler = metrics.Sampler(run / 'vram.tsv', gpu, target.engine_container)
    sampler.start()
    t0 = time.time()
    wait = threading.Event()
    with (run / 'healthz.jsonl').open('w') as fh:
        while time.time() - t0 < seconds:
            fh.write(
                json.dumps({'t': metrics.now(), 'h': metrics.healthz(target.engine_container)})
                + '\n'
            )
            fh.flush()
            wait.wait(30)
    return sampler.finish()
