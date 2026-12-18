"""T15: live sessions beside a batch background, one labelled run (``ot-live-sim`` + uploads)."""

from __future__ import annotations

import subprocess
import sys
import threading
from collections.abc import Sequence
from pathlib import Path

from . import client, metrics, results
from .target import AppTarget

HERE = Path(__file__).resolve().parent.parent.parent
SIM_TIMEOUT_S = 1800


def sim_command(
    sim: Path,
    corpus: Path,
    audio_root: Path,
    target: AppTarget,
    cookie: Path,
    engine: str,
    sessions: int,
    max_seconds: int,
    out: Path,
) -> list[str]:
    """The ``ot-live-sim run`` call: paced sessions minted through the API, via the UI port."""
    return [
        str(sim),
        'run',
        '--corpus',
        str(corpus),
        '--audio-root',
        str(audio_root),
        '--seed',
        '1',
        '--sessions',
        str(sessions),
        '--stagger-s',
        '5',
        '--engines',
        engine,
        '--mint',
        'api',
        '--api-url',
        target.ui_url,
        '--cookie-file',
        str(cookie),
        '--max-seconds',
        str(max_seconds),
        '--out',
        str(out),
    ]


def score_command(run: Path, lat: Path, hyp_dir: Path, python: str = sys.executable) -> list[str]:
    """The live latency scorer call for one run's event log."""
    return [
        python,
        str(HERE / 'bench' / 'score_live_latency.py'),
        '--run',
        str(run),
        '--out',
        str(lat),
        '--hyp-dir',
        str(hyp_dir),
    ]


def batch_upload(
    target: AppTarget, root: Path, n: int, offset: int, tag: str, name_prefix: str
) -> dict[str, str]:
    """Upload ``n`` AMI train meetings from ``offset`` as fast as the API takes them."""
    token, _csrf = client.login(target)
    started = metrics.now()
    for row in results.select_train(client.manifest_rows(root), n, offset):
        path = root / row['audio_path']
        r = client.upload_one(
            target, token, path, f'{name_prefix}-{tag}-{path.name}', None, prepare=False
        )
        print(row['meeting_id'], r[1].get('upload_status'), flush=True)
    return {'tag': tag, 'upload_start': started, 'upload_end': metrics.now()}


def run_live(
    target: AppTarget,
    out: Path,
    name: str,
    sim: Path,
    corpus: Path,
    audio_root: Path,
    engine: str,
    sessions: int,
    max_seconds: int,
) -> int:
    """Run the sessions and score them; returns the simulator's exit code."""
    cookie = out / 'cookie.txt'
    client.write_cookie_file(target, cookie)
    cmd = sim_command(
        sim,
        corpus,
        audio_root,
        target,
        cookie,
        engine,
        sessions,
        max_seconds,
        out / f'{name}.jsonl',
    )
    with (out / f'{name}.sim.log').open('w') as log:
        rc = subprocess.run(
            cmd, stdout=log, stderr=subprocess.STDOUT, timeout=SIM_TIMEOUT_S, check=False
        ).returncode
    subprocess.run(
        score_command(out / f'{name}.jsonl', out / f'{name}.lat.json', out / f'{name}-hyp'),
        stdout=subprocess.DEVNULL,
        check=True,
        timeout=600,
    )
    return rc


def t15(
    target: AppTarget,
    out: Path,
    mode: str,
    tag: str,
    gpu: int,
    sim: Path,
    corpus: Path,
    audio_root: Path,
    engine: str,
    sessions: int,
    max_seconds: int,
    batch_files: int,
    batch_offset: int,
    name_prefix: str,
) -> Sequence[str]:
    """Mode ``B`` batch alone, ``L`` live alone, ``LB`` live with the batch uploaded at the start.

    Scrapes engine metrics and card memory around the live part. Returns the log lines to print.
    """
    out.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    container = target.engine_container
    if mode == 'B':
        lines.append(
            str(batch_upload(target, audio_root, batch_files, batch_offset, tag, name_prefix))
        )
        return lines
    metrics.scrape(container, out / f'{mode}-{tag}-before.prom')
    metrics.vram_snapshot(gpu, out / f'{mode}-{tag}-before.vram')
    upload: threading.Thread | None = None
    if mode == 'LB':
        upload = threading.Thread(
            target=batch_upload,
            args=(target, audio_root, batch_files, batch_offset, tag, name_prefix),
        )
        upload.start()
    rc = run_live(
        target, out, f'{mode}-{tag}', sim, corpus, audio_root, engine, sessions, max_seconds
    )
    lines.append(f'live rc={rc}')
    metrics.scrape(container, out / f'{mode}-{tag}-after.prom')
    metrics.vram_snapshot(gpu, out / f'{mode}-{tag}-after.vram')
    if upload:
        upload.join()
    return lines


def timing(target: AppTarget, tag: str, name_prefix: str) -> dict:
    """Per-batch throughput read once from the database, after the fact."""
    return results.batch_summary(tag, client.uploaded_rows(target, f'{name_prefix}-{tag}-%'))
