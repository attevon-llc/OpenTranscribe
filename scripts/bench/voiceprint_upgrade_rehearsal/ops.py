"""`force-stop` and `measure`: disturbing and observing a running upgrade."""

from __future__ import annotations

import json
import statistics
import time
from pathlib import Path
from typing import Any

from .runner import Runner
from .stack import Stack

TERMINAL_STATES = frozenset({'complete', 'failed', 'stopped'})
PROBE_BUDGET = 1.10  # plan 9.3: the interactive median may rise by at most 10%


def probe_verdict(baseline_s: list[float], loaded_s: list[float]) -> dict[str, Any]:
    """Compare loaded probe latency with baseline latency against the allowed budget."""
    base, loaded = statistics.median(baseline_s), statistics.median(loaded_s)
    return {
        'baseline_median_s': base,
        'loaded_median_s': loaded,
        'ratio': loaded / base,
        'pass': loaded <= base * PROBE_BUDGET,
    }


def throughput(samples: list[dict[str, Any]], library_hours: float) -> dict[str, Any]:
    """Library-hours migrated per wall-hour over the observed window (complete runs only)."""
    if len(samples) < 2:
        return {'library_hours_per_wall_hour': None}
    wall_h = (samples[-1]['t'] - samples[0]['t']) / 3600.0
    done = samples[-1].get('status', {}).get('state') == 'complete'
    return {
        'elapsed_s': wall_h * 3600.0,
        'complete': done,
        'library_hours': library_hours,
        'library_hours_per_wall_hour': library_hours / wall_h if done and wall_h > 0 else None,
    }


def force_stop(rn: Runner, stack: Stack, args: Any) -> int:
    """Container restart through opentr.sh; never a signal to a process (CLAUDE.md)."""
    if args.at_percent is not None or args.at_phase:
        deadline = time.monotonic() + args.wait_s
        while not rn.dry_run:
            status = stack.api(rn, 'GET', '/api/admin/voiceprint-upgrade')
            pct = stack.api(rn, 'GET', '/api/voiceprint-upgrade/banner').get('percent', 0)
            if (args.at_percent is not None and pct >= args.at_percent) or status.get(
                'phase'
            ) == args.at_phase:
                break
            if time.monotonic() > deadline:
                raise SystemExit('the trigger was not reached within --wait-s')
            time.sleep(10)
        else:
            rn.note(
                f'would wait up to {args.wait_s} s for percent>={args.at_percent} / phase={args.at_phase}'
            )
    rn.run(['./opentr.sh', 'restart-backend', '--fresh', stack.name, '--only', args.service])
    return 0


def _probe(rn: Runner, stack: Stack, args: Any) -> int:
    times: list[float] = []
    if rn.dry_run:
        rn.note(
            f'would upload {args.probe_file} x{args.probe_n} and time each to completed ({args.probe_label})'
        )
        return 0
    from e2e_bench.backend_api import poll_task_completion, upload_file_via_api

    token = stack.token()
    for _ in range(args.probe_n):
        t0 = time.monotonic()
        _, body, _ = upload_file_via_api(stack.api_url(), token, str(args.probe_file))
        if not poll_task_completion(stack.api_url(), body['uuid'], token, timeout=args.timeout_s):
            raise SystemExit('probe file did not complete in time')
        times.append(time.monotonic() - t0)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / f'probe-{args.probe_label}.json').write_text(
        json.dumps({'seconds': times}, indent=2) + '\n'
    )
    base, loaded = args.out / 'probe-baseline.json', args.out / 'probe-loaded.json'
    if base.is_file() and loaded.is_file():
        verdict = probe_verdict(*(json.loads(p.read_text())['seconds'] for p in (base, loaded)))
        (args.out / 'probe-verdict.json').write_text(json.dumps(verdict, indent=2) + '\n')
        print(json.dumps(verdict))
        return 0 if verdict['pass'] else 1
    return 0


def _poll(rn: Runner, stack: Stack, args: Any) -> int:
    if args.throttle is not None:
        stack.api(rn, 'PUT', '/api/admin/voiceprint-upgrade/throttle', {'pct': args.throttle})
    if rn.dry_run:
        rn.note(
            f'would poll /api/admin/voiceprint-upgrade every {args.interval_s} s for at most '
            f'{args.timeout_s} s, writing samples.jsonl and summary.json to {args.out}'
        )
        return 0
    args.out.mkdir(parents=True, exist_ok=True)
    hours = float(
        stack.psql(
            rn, "SELECT COALESCE(sum(duration),0)/3600.0 FROM media_file WHERE status='completed'"
        )
    )
    samples: list[dict[str, Any]] = []
    deadline = time.monotonic() + args.timeout_s
    with (args.out / 'samples.jsonl').open('w') as fh:
        while time.monotonic() < deadline:
            sample = {
                't': time.time(),
                'status': stack.api(rn, 'GET', '/api/admin/voiceprint-upgrade'),
            }
            samples.append(sample)
            fh.write(json.dumps(sample) + '\n')
            fh.flush()
            if sample['status'].get('state') in TERMINAL_STATES:
                break
            time.sleep(args.interval_s)
    summary = throughput(samples, hours) | {'throttle_pct': args.throttle}
    (args.out / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    print(json.dumps(summary))
    return 0 if samples and samples[-1]['status'].get('state') == 'complete' else 1


def measure(rn: Runner, stack: Stack, args: Any) -> int:
    """Poll the run's progress, or time one probe when ``--probe-label`` is given."""
    return _probe(rn, stack, args) if args.probe_label else _poll(rn, stack, args)


def add_force_stop_arguments(p: Any) -> None:
    """Add the arguments of the force-stop step to ``p``."""
    p.add_argument(
        '--service', default='celery-cpu-worker', help='service to restart (default: %(default)s)'
    )
    p.add_argument(
        '--at-percent', type=int, help='wait until the banner percent reaches this, then restart'
    )
    p.add_argument('--at-phase', help='wait until the run is in this phase, then restart')
    p.add_argument('--wait-s', type=int, default=7200, help='bound on the wait for the trigger')


def add_measure_arguments(p: Any) -> None:
    """Add the arguments of the measure step to ``p``."""
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--throttle', type=int, help='set the throttle (5..100) before polling')
    p.add_argument('--interval-s', type=int, default=30)
    p.add_argument(
        '--timeout-s', type=int, default=6 * 3600, help='bound on the polling / each probe'
    )
    p.add_argument(
        '--probe-label',
        choices=('baseline', 'loaded'),
        help='instead of polling, time the interactive probe; run baseline with no upgrade, '
        'loaded while one runs',
    )
    p.add_argument('--probe-file', type=Path, default=Path('benchmark/test_audio/0.5h_1899s.wav'))
    p.add_argument('--probe-n', type=int, default=3)
