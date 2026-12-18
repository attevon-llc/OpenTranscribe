"""Command line of ``scripts/bench/paper_benchmark.py``: one command per leg, plus the analysis steps."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from paper_bench import (
    admin,
    coldstart,
    collect,
    figures,
    hostcheck,
    ladder_cli,
    legs,
    manifest,
    numbers,
    plan,
    run,
    schedule,
    tables,
)
from paper_bench.systems import REPO, TIMING_LEGS

EXIT_USAGE = 2


def _window_id() -> str:
    return datetime.now(UTC).strftime('%Y%m%dT%H%M')


def _options(args: argparse.Namespace) -> run.Options:
    return run.Options(
        dry_run=args.dry_run,
        window_id=args.window_id or ('dry-run' if args.dry_run else _window_id()),
        only=tuple(x for x in (args.only or '').split(',') if x),
        sets=tuple(x for x in (args.set or '').split(',') if x),
        whisper_spelling=args.whisper_spelling,
        freeze_tag=args.freeze_tag,
        timed_passes=args.timed_passes,
        schedule_seed=args.seed,
        skip_preflight=args.dry_run,
        worktree_root=args.worktree_root,
        env_source=args.env_source,
        bin_dir=args.engine_bin_dir,
        spike_bin_dir=args.spike_bin_dir,
        det_model=args.det_model,
        det_windows=args.det_windows,
        det_recording=args.det_recording,
        forced_alignment=tuple(x for x in (args.forced_alignment or '').split(',') if x),
    )


def _cmd_run(args: argparse.Namespace) -> int:
    known = legs.dry_run_legs()
    if args.leg not in known:
        print(f'unknown leg {args.leg!r}; known: {sorted(known)}', file=sys.stderr)
        return EXIT_USAGE
    if args.leg in TIMING_LEGS and not args.window:
        print('a timing leg needs --window Wn (it picks the set and the seed)', file=sys.stderr)
        return EXIT_USAGE
    return int(legs.dispatch(args.leg, _options(args), print, args.window))


def _cmd_window(args: argparse.Namespace) -> int:
    """A whole exclusive window as one command: sessions in order, each only if it still fits."""
    win = schedule.WINDOWS[args.window]
    groups = plan.groups_of(win.set_name, tuple(x for x in (args.only or '').split(',') if x))
    total = sum(e['duration_s'] for g in groups for e in g.entries)
    n_files = sum(len(g.entries) for g in groups)
    estimates = schedule.window_plan(args.window, total, n_files, timed=args.timed_passes)
    if args.systems:
        wanted = [x for x in args.systems.split(',') if x]
        estimates = [
            (
                s,
                schedule.estimate_session_minutes(
                    s, total, n_files, timed=args.timed_passes or win.timed
                ),
            )
            for s in (schedule.session_for(args.window, w) for w in wanted)
        ]
    print(
        f'window {args.window} ({win.title}, {win.set_name}): '
        + ', '.join(f'{s.leg or s.system} ~{m:.0f} min' for s, m in estimates)
    )
    deadline = time.monotonic() + args.window_minutes * 60
    window_id = args.window_id or ('dry-run' if args.dry_run else _window_id())
    if not args.dry_run:
        hostcheck.write_owner(
            f'opentranscribe | paper timing window {args.window} | since {_window_id()}'
        )
    try:
        for session, estimate in estimates:
            left = (deadline - time.monotonic()) / 60 if not args.dry_run else args.window_minutes
            name = session.leg or session.system
            if not schedule.session_fits(left, estimate):
                print(
                    f'SKIP session {name}: needs ~{estimate:.0f} min, {left:.0f} left in the window'
                )
                continue
            args.window_id = window_id
            code = int(legs.run_session(args.window, session, _options(args)))
            if code:
                return code
    finally:
        if not args.dry_run:
            hostcheck.clear_owner()
    return 0


def _cmd_schedule(args: argparse.Namespace) -> int:
    win = schedule.WINDOWS[args.window]
    groups = plan.groups_of(win.set_name)
    ids = plan.all_recordings(groups)
    total = sum(e['duration_s'] for g in groups for e in g.entries)
    doc = {
        'window': args.window,
        'set': win.set_name,
        'seed': args.seed,
        'sessions': [
            {
                'system': session.system,
                'leg': session.leg or f'T-{session.system}',
                'kind': session.kind,
                'estimate_min': round(minutes, 1),
                'passes': [
                    {
                        'index': p.index,
                        'kind': p.kind,
                        'concurrency': p.concurrency,
                        'seed': p.seed,
                        'order': list(p.order),
                    }
                    for p in schedule.session_passes(
                        args.window,
                        session.system,
                        ids,
                        schedule_seed=args.seed,
                        timed=win.timed,
                        levels=session.levels,
                    )
                ]
                if session.kind == 'timing'
                else [],
            }
            for session, minutes in schedule.window_plan(args.window, total, len(ids))
        ],
    }
    print(json.dumps(doc, indent=2))
    return 0


def _cmd_list(_: argparse.Namespace) -> int:
    """Every leg id and every window with its sessions: what ``run`` and ``window`` accept."""
    print('legs (run --leg ID [--window Wn]): ' + ' '.join(legs.dry_run_legs()))
    for window, win in schedule.WINDOWS.items():
        print(f'{window} {win.title} [{win.set_name}]')
        for session in win.sessions:
            leg = (session.leg or f'T-{session.system}') + ('-align' if session.align else '')
            print(f'    {session.kind:<9} {leg} on {session.system}')
    return 0


def _cmd_manifest(args: argparse.Namespace) -> int:
    rows = manifest.model_table(args.engine_manifest)
    print(manifest.latex_rows(rows) if args.latex else json.dumps(rows, indent=2))
    return 0


def _cmd_stats(args: argparse.Namespace) -> int:
    doc = collect.build_stats(
        args.docs_root, args.thresholds, n_resamples=args.resamples, seed=args.seed
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(doc, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    print(f'wrote {args.out}')
    return 0


def _cmd_numbers(args: argparse.Namespace) -> int:
    doc = json.loads(args.stats.read_text(encoding='utf-8'))
    args.out.write_text(numbers.tex_numbers(doc), encoding='utf-8')
    print(f'wrote {args.out}')
    return 0


def _cmd_tables(args: argparse.Namespace) -> int:
    doc = json.loads(args.stats.read_text(encoding='utf-8'))
    try:
        written = tables.write_tables(doc, args.out_dir, args.results_root)
    except tables.TablesError as exc:
        print(f'refused: {exc}', file=sys.stderr)
        return 1
    print('wrote ' + ', '.join(str(p) for p in written))
    return 0


def _cmd_figures(args: argparse.Namespace) -> int:
    doc = json.loads(args.stats.read_text(encoding='utf-8'))
    written = [
        figures.accuracy_figure(doc, args.out_dir / 'accuracy.pdf'),
        figures.speed_figure(doc, args.out_dir / 'speed.pdf'),
    ]
    names = ', '.join(str(p) for p in written if p)
    print(f'wrote {names}' if names else 'no figure (no data)')
    return 0


def _cmd_cleanup_uploads(args: argparse.Namespace) -> int:
    """Delete a pass's uploads (the stack is addressed through ``COMPOSE_PROJECT_NAME``)."""
    from bench_parallel.backend_api import delete_uploaded_files, get_valid_token

    metrics = json.loads(args.metrics.read_text(encoding='utf-8'))
    uuids = [f['uuid'] for f in metrics.get('files', []) if f.get('uuid')]
    left = delete_uploaded_files(get_valid_token(), uuids)
    print(f'deleted {len(uuids) - left} of {len(uuids)} uploads')
    return 1 if left else 0


def _cmd_forced_alignment(args: argparse.Namespace) -> int:
    """Switch forced alignment on or off on the stack ``COMPOSE_PROJECT_NAME`` names."""
    try:
        if args.reset:
            admin.reset_forced_alignment()
            print('forced_alignment_languages: back to the default (off)')
        else:
            print(f'forced_alignment_languages: {admin.set_forced_alignment(args.languages)}')
    except admin.AdminError as exc:
        print(f'forced-alignment: {exc}', file=sys.stderr)
        return int(admin.EXIT_UNREACHABLE)
    return 0


def _cmd_api_url(_: argparse.Namespace) -> int:
    """Print the backend URL of the stack ``COMPOSE_PROJECT_NAME`` names."""
    try:
        print(admin.api_url())
    except admin.AdminError as exc:
        print(f'api-url: {exc}', file=sys.stderr)
        return int(admin.EXIT_UNREACHABLE)
    return 0


def _cmd_cold_start(args: argparse.Namespace) -> int:
    """One cold-start round of the engine or of the v0.7.0 GPU worker; writes its JSON."""
    if args.kind == 'worker' and not (args.fresh and args.cwd):
        print('cold-start worker needs --fresh and --cwd', file=sys.stderr)
        return EXIT_USAGE
    try:
        if args.kind == 'engine':
            doc = coldstart.engine_round(
                args.container, args.models_dir, wipe_kernels=args.wipe_kernel_cache
            )
        else:
            doc = coldstart.worker_round(args.fresh, args.cwd, args.container, args.models_dir)
    except (coldstart.ColdStartError, OSError, subprocess.SubprocessError) as exc:
        print(f'cold-start: {exc}', file=sys.stderr)
        return 1
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(doc, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(doc))
    return 0


def _add_run_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument('--dry-run', action='store_true', help='print every step, run none')
    p.add_argument('--only', help='comma-separated recording ids (a small selection)')
    p.add_argument('--window-id', help='label of this run (default: UTC timestamp)')
    p.add_argument('--seed', type=int, default=schedule.DEFAULT_SEED, help='schedule seed')
    p.add_argument('--timed-passes', type=int, help="per level (default: the window's own)")
    p.add_argument(
        '--whisper-spelling',
        type=Path,
        help='another Whisper spelling map (default: the pinned one)',
    )
    p.add_argument('--freeze-tag', help='annotated tag of the engine freeze (system C)')
    p.add_argument(
        '--worktree-root', type=Path, help='holds the paper-v070* and paper-v080 worktrees'
    )
    p.add_argument(
        '--engine-bin-dir',
        type=Path,
        help='holds ot-live-sim and ot-engine-bench (default: <paper-v080>/engine/target/release)',
    )
    p.add_argument('--spike-bin-dir', type=Path, help='holds spike-speakrs-diarize (leg U)')
    p.add_argument('--det-model', type=Path, help='leg B-1: exported Whisper model directory')
    p.add_argument('--det-windows', type=Path, help="leg B-1: the oracle's windows/ directory")
    p.add_argument('--det-recording', help='leg B-1: the recording to decode')
    p.add_argument(
        '--forced-alignment',
        metavar='LANGS',
        help='comma-separated ISO 639-1 codes: switch CTC forced alignment on for the leg '
        '(engine.forced_alignment_languages through the admin API; the results go to <leg>-align)',
    )
    p.add_argument(
        '--env-source',
        type=Path,
        help='the .env copied into each v0.7.0 worktree that has none (default: the main checkout)',
    )


def build_parser() -> argparse.ArgumentParser:
    """The argument parser with one sub-command per step of the paper run."""
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest='command', required=True)
    p = sub.add_parser(
        'run', help='one leg: A-C A-B A-A A-Bfp16 (accuracy) or T-<system> (a session)'
    )
    p.add_argument('--leg', required=True)
    p.add_argument('--set', help='comma-separated manifests instead of the leg default')
    p.add_argument('--window', choices=sorted(schedule.WINDOWS), help='for a T-<system> leg')
    _add_run_flags(p)
    p.set_defaults(func=_cmd_run)
    p = sub.add_parser('window', help='a whole exclusive timing window: its sessions in order')
    p.add_argument('--window', choices=sorted(schedule.WINDOWS), required=True)
    p.add_argument('--window-minutes', type=float, default=60.0)
    p.add_argument('--systems', help="comma-separated systems to run instead of the window's own")
    p.set_defaults(set=None)
    _add_run_flags(p)
    p.set_defaults(func=_cmd_window)
    p = sub.add_parser('schedule', help='print the seeded pass orders and estimates of a window')
    p.add_argument('--window', choices=sorted(schedule.WINDOWS), required=True)
    p.add_argument('--seed', type=int, default=schedule.DEFAULT_SEED)
    p.set_defaults(func=_cmd_schedule)
    p = sub.add_parser(
        'cold-start', help='one cold-start round (stop or restart, evict, start, time)'
    )
    p.add_argument('kind', choices=('engine', 'worker'))
    p.add_argument('--container', required=True)
    p.add_argument('--models-dir', type=Path, required=True)
    p.add_argument(
        '--wipe-kernel-cache', action='store_true', help='engine: also empty the CUDA JIT cache'
    )
    p.add_argument('--fresh', help='worker: the fresh stack to restart the GPU worker of')
    p.add_argument('--cwd', type=Path, help='worker: the stack worktree to run opentr.sh from')
    p.add_argument('--out', type=Path, required=True)
    p.set_defaults(func=_cmd_cold_start)
    p = sub.add_parser('list', help='the legs and the 13 windows with their sessions')
    p.set_defaults(func=_cmd_list)
    p = sub.add_parser('manifest', help='model table from engine/models/manifest.toml')
    p.add_argument(
        '--engine-manifest', type=Path, default=REPO / 'engine' / 'models' / 'manifest.toml'
    )
    p.add_argument('--latex', action='store_true')
    p.set_defaults(func=_cmd_manifest)
    p = sub.add_parser('stats', help='ot-paper-stats/v1 from the committed score and run files')
    p.add_argument(
        '--docs-root',
        type=Path,
        default=REPO / 'docs' / 'results' / 'benchmarks' / 'v080' / 'paper',
    )
    p.add_argument(
        '--thresholds',
        type=Path,
        default=REPO / 'docs' / 'results' / 'benchmark-corpus' / 'parity_thresholds.json',
    )
    p.add_argument(
        '--out',
        type=Path,
        default=REPO / 'docs' / 'results' / 'benchmarks' / 'v080' / 'paper' / 'stats.json',
    )
    p.add_argument('--resamples', type=int, default=10_000)
    p.add_argument('--seed', type=int, default=schedule.DEFAULT_SEED)
    p.set_defaults(func=_cmd_stats)
    p = sub.add_parser('numbers', help='numbers.tex from a stats file')
    p.add_argument('--stats', type=Path, required=True)
    p.add_argument('--out', type=Path, default=REPO / 'docs' / 'whitepaper' / 'numbers.tex')
    p.set_defaults(func=_cmd_numbers)
    p = sub.add_parser('tables', help='LaTeX result tables (booktabs) from a stats file')
    p.add_argument('--stats', type=Path, required=True)
    p.add_argument(
        '--results-root',
        type=Path,
        default=REPO / 'docs' / 'results' / 'benchmarks' / 'v080' / 'paper',
        help='score files under it must all be AMI/ICSI',
    )
    p.add_argument('--out-dir', type=Path, default=REPO / 'docs' / 'whitepaper' / 'tables')
    p.set_defaults(func=_cmd_tables)
    p = sub.add_parser('figures', help='figure PDFs from a stats file')
    p.add_argument('--stats', type=Path, required=True)
    p.add_argument('--out-dir', type=Path, default=REPO / 'docs' / 'whitepaper' / 'figures')
    p.set_defaults(func=_cmd_figures)
    p = sub.add_parser(
        'api-url', help='print the backend URL of the stack COMPOSE_PROJECT_NAME names'
    )
    p.set_defaults(func=_cmd_api_url)
    p = sub.add_parser(
        'forced-alignment',
        help='set or reset engine.forced_alignment_languages on a stack (admin API)',
    )
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument('--languages', type=lambda s: [x for x in s.split(',') if x])
    group.add_argument('--reset', action='store_true')
    p.set_defaults(func=_cmd_forced_alignment)
    p = sub.add_parser(
        'cleanup-uploads', help='delete the uploads a pass kept (stack via COMPOSE_PROJECT_NAME)'
    )
    p.add_argument('--metrics', type=Path, required=True)
    p.set_defaults(func=_cmd_cleanup_uploads)
    ladder_cli.register(sub, _add_run_flags, _options)
    return ap


def main(argv: list[str] | None = None) -> int:
    """Entry point: parse ``argv`` and run the chosen sub-command; returns the exit code."""
    args = build_parser().parse_args(argv)
    return int(args.func(args))
