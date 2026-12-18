"""Watch a soak that the app runs itself: a local watch source importing a materialised folder.

Starts nothing and uploads nothing, and times nothing the app already records. Every sample holds
what the database does not: card memory, the compose project's containers (memory, RestartCount),
engine /healthz, and a cheap progress count (the source's import counts from the API, the media
files' statuses from one grouped query). Throughput, latency and stage real-time factors are read
back by ``soak-report`` from the app's pipeline timing tables.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

from . import client, metrics, watch
from .soak_sample import take_sample
from .target import AppTarget

FAILED = ('error', 'failed', 'cancelled')
SETTLED = ('completed', *FAILED)
COUNT_SQL = (
    'SELECT status, count(*) FROM media_file '
    "WHERE upload_time >= to_timestamp((:'lo')::float8) GROUP BY status"
)


def progress(target: AppTarget, token: str, source: str, since_epoch: float) -> dict[str, Any]:
    """Import and processing counts since ``since_epoch``."""
    stats = watch.source_stats(target, token, source)
    media = {s: int(n) for s, n in client.psql(target, COUNT_SQL, lo=str(since_epoch))}
    failed = sum(media.get(s, 0) for s in FAILED) + stats.get('error', 0)
    processing = media.get('processing', 0)
    queued = sum(n for s, n in media.items() if s not in SETTLED and s != 'processing')
    queued += stats.get('pending', 0) + stats.get('waiting_for_parts', 0)
    return {
        'discovered': stats.get('total', 0),
        'imported': stats.get('imported', 0),
        'skipped': stats.get('skipped', 0),
        'queued': queued,
        'processing': processing,
        'completed': media.get('completed', 0),
        'failed': failed,
        'in_flight': queued + processing,
        'errors': failed,
    }


def idle(counts: dict[str, Any]) -> bool:
    """True when files were found and none is waiting or running."""
    return bool(counts['discovered'] > 0 and counts['in_flight'] == 0)


def monitor_run(
    target: AppTarget,
    out: Path,
    label: str,
    source: str,
    seconds: float,
    gpu: int,
    sample_every: float,
    until_done: bool = False,
) -> dict[str, Any]:
    """Sample for ``seconds`` (or until the import has ended, with ``until_done``).

    Writes ``samples.jsonl``, ``vram.tsv`` and ``monitor.json`` (the source and the wall-clock
    window the report reads the database over) under ``<out>/runs/<label>/``.
    """
    if not target.project:
        raise SystemExit('soak-monitor needs the compose project (--project or --fresh)')
    run = out / 'runs' / label
    run.mkdir(parents=True, exist_ok=True)
    token, _csrf = client.login(target)
    card = metrics.Sampler(run / 'vram.tsv', gpu, target.engine_container)
    card.start()
    start_epoch, t0 = time.time(), time.monotonic()
    wait = threading.Event()
    last: dict[str, Any] = {}
    try:
        with (run / 'samples.jsonl').open('a') as fh:
            while True:
                elapsed = time.monotonic() - t0
                last = progress(target, token, source, start_epoch)
                fh.write(json.dumps(take_sample(target, gpu, elapsed, last)) + '\n')
                fh.flush()
                if elapsed >= seconds or (until_done and idle(last)):
                    break
                wait.wait(sample_every)
    finally:
        peak = card.finish()
    summary = {
        'label': label,
        'source': source,
        'project': target.project,
        'start_epoch_ms': int(start_epoch * 1000),
        'end_epoch_ms': int(time.time() * 1000),
        'seconds_requested': seconds,
        'elapsed_s': round(time.monotonic() - t0, 1),
        'peak_vram_mib': peak,
        'progress': last,
    }
    (run / 'monitor.json').write_text(json.dumps(summary, indent=1))
    return summary
