#!/usr/bin/env python3
r"""Drive a RUNNING OpenTranscribe stack the way a user does, and record what it did.

The tool behind the REALAPP and T15 measurements: upload AMI meetings through the API (optionally
with a per-file model), wait for them, and read back the transcripts, stage timings, real-time
factors, the card's memory and the engine's resident models; run live sessions beside a batch
background; time a batch from the database. It starts no stack and no engine and needs no GPU of
its own; the stack is named, never guessed (`--fresh NAME` or `--project P`, resolved through
compose labels by `scripts/lib/stack_target.py`; or give the four overrides). Run it with the
backend venv's interpreter. Dev admin credentials come from E2E_ADMIN_EMAIL / E2E_ADMIN_PASSWORD
(defaults: the documented dev account).

    # meetings with a per-file model ('-' = none: the deployment default); run dir OUT/runs/LABEL/
    stack-app-runs.py upload --fresh gs --speech-root DIR --out OUT --label s3-large-v3 \
        --model large-v3 ES2011b [IS1008b ...]
    # 18 minutes of no load: card memory and /healthz every 30 s (the idle-unload check)
    stack-app-runs.py idle --fresh gs --out OUT --label idle --seconds 1080
    stack-app-runs.py healthz --fresh gs --out OUT --name base
    # T15: B batch alone, L live alone, LB live with the batch uploaded at the start
    stack-app-runs.py t15 --fresh gs --speech-root DIR --out OUT --mode LB --tag static \
        --sim-bin PATH/ot-live-sim --corpus ami_dev4.json
    stack-app-runs.py batch-timing --fresh gs --tag static     # throughput of a tagged batch
    # soak: the app imports a materialised folder through a local watch source; this only watches
    stack-app-runs.py soak-monitor --fresh gs --out OUT --label l3 --source WATCH_SOURCE_UUID \
        --seconds 21600 --sample-every 15
    stack-app-runs.py soak-report OUT/runs/l3 [--explained FILE]    # writes report.md next to it

`upload` writes `run.json` (per job: status, models, queue wait, upload-to-done, RTFx, ASR RTFx,
stage times, hypothesis word counts), `hyp/<id>.json` (`ot-parity-hyp/v1`, score them with
`scripts/bench/score_asr_parity.py`), `vram.tsv` (card MiB every 0.5 s), `*-resident.jsonl` (resident
models and VRAM kinds on every change) and the engine `/healthz` before and after.
`soak-monitor` starts and uploads nothing: a local watch source (made from a folder that
`scripts/bench/soak_corpus_manifest.py --materialize` filled; recipe in `scripts/notes/soak-watch-source.md`)
does the importing, and every `--sample-every` s it writes to `samples.jsonl` the card MiB, memory and
RestartCount of the compose project's own containers only, engine /healthz and a progress count. It
times no file itself. `soak-report RUN_DIR --fresh NAME` reads the run's window from the app's own
tables (`file_pipeline_timing`, `pipeline_stage_record`; needs ENABLE_BENCHMARK_TIMING=true, and a
window with no timing rows FAILS) and writes `report.md` and `db-window.json`: per-hour files, audio
hours, end-to-end / perceived / indexed latency, stage RTF, failures with reasons, and the pass
criteria. Exit 0 pass, 1 fail, 2 not enough duration (under 2 h) for the trend checks;
`--explained FILE` lists `file name<TAB>reason` of failed files the input explains. `t15` writes
`<mode>-<tag>.jsonl` (the simulator's events), `.lat.json` (`scripts/bench/score_live_latency.py`),
metrics scrapes (`.prom`) and card snapshots (`.vram`) around the live part. `--speech-root` is
the dataset root holding `MANIFEST.tsv` and the audio (env OT_SPEECH_ROOT); `--gpu` is the
nvidia-smi index of the stack's card (default 1: GPU 0 and 2 are never sampled by default).
Exit codes: 0 done, 1 a job did not complete or the simulator failed (`soak-report`: 1 failed
criteria), 2 usage (`soak-report`: 2 insufficient duration).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import cast

sys.path.insert(0, str(Path(__file__).resolve().parent))

from stack_app import metrics, runs, soak_db, soak_monitor, soak_report, t15
from stack_app.target import add_target_args, resolve_target

DEADLINE_S = 3000


def cmd_upload(a: argparse.Namespace) -> int:
    """Upload meetings and record the run."""
    summary = runs.upload_run(
        resolve_target(a),
        a.out,
        a.label,
        a.model,
        a.meetings,
        a.speech_root,
        a.gpu,
        a.deadline_s,
        a.name_prefix,
    )
    jobs = summary['jobs']
    print(json.dumps({k: v for k, v in summary.items() if k != 'jobs'}, default=str))
    for rid, job in jobs.items():
        print(
            rid,
            {
                k: job.get(k)
                for k in (
                    'status',
                    'whisper_model',
                    'asr_model',
                    'queue_wait_s',
                    'upload_to_done_s',
                    'rtfx',
                    'asr_rtfx',
                    'stages_ms',
                    'hyp_words',
                    'hyp_words_timed',
                )
            },
        )
    return 0 if jobs and all(j.get('status') == 'completed' for j in jobs.values()) else 1


def cmd_idle(a: argparse.Namespace) -> int:
    """Sample with no load."""
    print('peak', runs.idle_run(resolve_target(a), a.out, a.label, a.seconds, a.gpu))
    return 0


def cmd_healthz(a: argparse.Namespace) -> int:
    """Save the engine's /healthz."""
    doc = metrics.healthz(resolve_target(a).engine_container)
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / f'{a.name}.json').write_text(json.dumps(doc, indent=1))
    print(json.dumps(doc)[:3000])
    return 0


def cmd_t15(a: argparse.Namespace) -> int:
    """One T15 run."""
    lines = t15.t15(
        resolve_target(a),
        a.out,
        a.mode,
        a.tag,
        a.gpu,
        a.sim_bin,
        a.corpus,
        a.speech_root,
        a.engine,
        a.sessions,
        a.max_seconds,
        a.batch_files,
        a.batch_offset,
        a.name_prefix,
    )
    print('\n'.join(lines))
    return 1 if any(line != 'live rc=0' and line.startswith('live rc=') for line in lines) else 0


def cmd_batch_timing(a: argparse.Namespace) -> int:
    """Throughput of a tagged batch, from the database."""
    print(json.dumps(t15.timing(resolve_target(a), a.tag, a.name_prefix)))
    return 0


def cmd_soak_monitor(a: argparse.Namespace) -> int:
    """Sample a stack while its watch source imports a soak folder; starts nothing."""
    seconds = a.seconds if a.seconds is not None else float('inf')
    until_done = a.until_done or a.seconds is None
    summary = soak_monitor.monitor_run(
        resolve_target(a),
        a.out,
        a.label,
        a.source,
        seconds,
        a.gpu,
        a.sample_every,
        until_done,
    )
    print(json.dumps(summary, default=str))
    return 0


def cmd_soak_report(a: argparse.Namespace) -> int:
    """Judge a soak run against the pass criteria, with its numbers read from the app's database."""
    saved = a.run_dir / 'db-window.json'
    if a.fresh or a.project or a.api_url:
        meta = json.loads((a.run_dir / 'monitor.json').read_text())
        data = soak_db.fetch_window(
            resolve_target(a), meta['start_epoch_ms'], meta['end_epoch_ms'], meta['source']
        )
        saved.write_text(json.dumps(data))
    elif saved.exists():
        data = json.loads(saved.read_text())
    else:
        raise SystemExit(
            'name the stack (--fresh/--project) to read its database, or give a run dir with db-window.json'
        )
    code = soak_report.report(a.run_dir, data, a.explained)
    print(f'{a.run_dir / "report.md"}: exit {code}')
    return cast(int, code)


def build_parser() -> argparse.ArgumentParser:
    """The subcommands."""
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    sub = ap.add_subparsers(dest='command', required=True)
    env = os.environ.get

    def common(p: argparse.ArgumentParser, out: bool = True, root: bool = False) -> None:
        add_target_args(p)
        p.add_argument('--gpu', type=int, default=1, help='nvidia-smi index of the stack card')
        p.add_argument('--name-prefix', default='run', help='prefix of the uploaded file names')
        if out:
            p.add_argument('--out', type=Path, required=True)
        if root:
            p.add_argument(
                '--speech-root',
                type=Path,
                default=env('OT_SPEECH_ROOT'),
                required=not env('OT_SPEECH_ROOT'),
                help='dataset root with MANIFEST.tsv',
            )

    up = sub.add_parser('upload', help='upload meetings through the API and record the run')
    common(up, root=True)
    up.add_argument('--label', required=True)
    up.add_argument('--model', default='-', help="per-file model, '-' = the deployment default")
    up.add_argument('--deadline-s', type=int, default=DEADLINE_S)
    up.add_argument('meetings', nargs='+', help='AMI meeting ids, e.g. ES2011b')
    up.set_defaults(func=cmd_upload)

    idle = sub.add_parser('idle', help='sample card memory and /healthz with no load')
    common(idle)
    idle.add_argument('--label', required=True)
    idle.add_argument('--seconds', type=int, required=True)
    idle.set_defaults(func=cmd_idle)

    hz = sub.add_parser('healthz', help="save the engine's /healthz")
    common(hz)
    hz.add_argument('--name', required=True)
    hz.set_defaults(func=cmd_healthz)

    sm = sub.add_parser('soak-monitor', help='sample a stack while a watch source imports')
    common(sm)
    sm.add_argument('--label', required=True)
    sm.add_argument('--source', required=True, help='uuid of the local watch source')
    sm.add_argument('--seconds', type=float, help='sample for this long (default: until done)')
    sm.add_argument('--until-done', action='store_true', help='stop once the import has ended')
    sm.add_argument('--sample-every', type=float, default=15)
    sm.set_defaults(func=cmd_soak_monitor)

    sr = sub.add_parser(
        'soak-report', help='pass criteria of a soak run, numbers from the database'
    )
    add_target_args(sr)
    sr.add_argument('run_dir', type=Path)
    sr.add_argument('--explained', type=Path, help='file name<TAB>reason of explained failed files')
    sr.set_defaults(func=cmd_soak_report)

    t = sub.add_parser('t15', help='live sessions beside a batch background')
    common(t, root=True)
    t.add_argument('--mode', choices=('B', 'L', 'LB'), required=True)
    t.add_argument('--tag', required=True, help='names the run and its uploaded files')
    t.add_argument(
        '--sim-bin', type=Path, default=env('OT_LIVE_SIM'), required=not env('OT_LIVE_SIM')
    )
    t.add_argument('--corpus', type=Path, required=True, help='ot-live-sim corpus json')
    t.add_argument('--engine', default='nvidia_streaming', help='live engine the sessions ask for')
    t.add_argument('--sessions', type=int, default=2)
    t.add_argument('--max-seconds', type=int, default=600)
    t.add_argument('--batch-files', type=int, default=60)
    t.add_argument('--batch-offset', type=int, default=20)
    t.set_defaults(func=cmd_t15)

    bt = sub.add_parser('batch-timing', help='throughput of a tagged batch, from the database')
    add_target_args(bt)
    bt.add_argument('--tag', required=True)
    bt.add_argument('--name-prefix', default='run')
    bt.set_defaults(func=cmd_batch_timing)
    return ap


def main(argv: list[str] | None = None) -> int:
    """Entry point."""
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == '__main__':
    raise SystemExit(main())
