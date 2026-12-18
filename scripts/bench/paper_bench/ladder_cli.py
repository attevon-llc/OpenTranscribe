"""``paper_benchmark.py ladder plan|run|report`` and the two precision calls the legs make.

``plan`` prints every leg the manifest gives, its state (done, pending) and the time it
should take; ``run`` runs the pending legs one at a time (``--dry-run`` prints every step of every
leg and runs none); ``report`` writes the rankings and charts from the committed results.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from paper_bench import (
    admin,
    ladder_estimate,
    ladder_models,
    ladder_report,
    ladder_results,
    ladder_run,
    ladder_systems,
    run,
)
from paper_bench.systems import ACCURACY_SETS, REPO, main_checkout

DOCS_ROOT = REPO / 'docs' / 'results' / 'benchmarks' / 'v080' / 'ladder'
EXIT_USAGE = 2
EXIT_PRECISION = 1


def _csv(text: str | None) -> list[str] | None:
    return None if not text else [x for x in text.split(',') if x]


def _legs(args: argparse.Namespace) -> list[ladder_systems.LadderLeg]:
    models, _ = ladder_models.load_models()
    legs = ladder_systems.build_legs(models)
    selected: list[ladder_systems.LadderLeg] = ladder_systems.select(
        legs,
        models=_csv(args.models),
        precisions=_csv(args.precisions),
        diar_modes=_csv(args.diar_modes),
    )
    return selected


def _sets(args: argparse.Namespace) -> list[str]:
    return _csv(args.set) or list(ACCURACY_SETS)


def _cmd_plan(args: argparse.Namespace) -> int:
    try:
        legs = _legs(args)
    except ladder_models.LadderError as exc:
        print(f'ladder plan: {exc}', file=sys.stderr)
        return EXIT_USAGE
    _, unsupported = ladder_models.load_models()
    sets = _sets(args)
    datasets = ladder_run.datasets_of(sets)
    audio_s = ladder_run.audio_seconds(sets)
    done = {leg.id for leg in legs if ladder_run.is_done(leg, args.docs_root, datasets)}
    table = json.loads(args.rtfx_table.read_text(encoding='utf-8')) if args.rtfx_table else {}
    recorded = ladder_results.recorded_rtfx(args.docs_root) if args.docs_root.is_dir() else {}
    estimate = ladder_estimate.estimate_ladder(legs, audio_s, recorded, table)
    by_id = {e.leg_id: e for e in estimate.legs}
    print(f'ladder: {len(legs)} legs, {audio_s / 3600:.2f} h of audio per leg ({", ".join(sets)})')
    for leg in legs:
        state = 'done' if leg.id in done else 'pending'
        est = by_id[leg.id]
        cost = f'{est.total_s / 60:6.1f} min  ASR {est.asr_rtfx:5.0f}x ({est.source})'
        print(f'  {state:<8} {leg.id:<48} {cost}')
    for item in unsupported:
        print(f'  not runnable  {item.set_name}: {item.reason}')
    todo = [e for e in estimate.legs if e.leg_id not in done]
    hours = sum(e.total_s for e in todo) / 3600
    print(
        f'legs {len(legs)}: runnable {len(estimate.legs)}, done {len(done)}, '
        f'pending {len(todo)}, not runnable per job {len(unsupported)}'
    )
    print(
        f'estimated GPU time of the pending legs: {hours:.1f} h (all runnable legs: '
        f'{estimate.total_s / 3600:.1f} h)'
    )
    print(
        f'assumptions: unmeasured ASR speed {ladder_estimate.ASSUMED_ASR_RTFX:.0f}x, diarization '
        f'{ladder_estimate.DIAR_RTFX:.0f}x, {ladder_estimate.LEG_OVERHEAD_S / 60:.0f} min per leg '
        'for stack start, restart, export and scoring'
    )
    return 0


def _cmd_run(args: argparse.Namespace, options: Callable[[argparse.Namespace], run.Options]) -> int:
    try:
        legs = _legs(args)
    except ladder_models.LadderError as exc:
        print(f'ladder run: {exc}', file=sys.stderr)
        return EXIT_USAGE
    sets = _sets(args)
    todo = ladder_run.pending(legs, args.docs_root, ladder_run.datasets_of(sets), force=args.force)[
        : args.limit or None
    ]
    gone = ladder_run.missing_int8(ladder_run.models_root(args.models_dir), todo)
    if gone:
        print(
            f'ladder run: no INT8 export of {", ".join(gone)} under '
            f'{ladder_run.models_root(args.models_dir)}; make them once, before the ladder, with '
            f'`OT_ENGINE_INT8_MODELS=all ./scripts/ops/download-models.sh --int8 all` '
            '(a stack reads that tree read-only and cannot write them)',
            file=sys.stderr,
        )
        if not args.dry_run:
            return EXIT_USAGE
    window = args.window_id or (
        'dry-run' if args.dry_run else datetime.now(UTC).strftime('%Y%m%dT%H%M')
    )
    opts = replace(
        options(args),
        window_id=window,
        sets=tuple(sets),
        docs_root=args.docs_root,
        raw_root=main_checkout() / 'benchmark' / 'results' / 'v080' / 'ladder',
    )
    print(f'ladder run: {len(todo)} of {len(legs)} legs to run (window {window})')
    for number, leg in enumerate(todo, 1):
        print(f'== leg {number}/{len(todo)}: {leg.id}')
        code = int(ladder_run.run_leg(leg, opts))
        if code:
            print(f'ladder run: stopped at {leg.id} (exit {code}); resume with the same command')
            return code
    return 0


def _cmd_report(args: argparse.Namespace) -> int:
    rows = ladder_results.collect_rows(args.docs_root)
    if not rows:
        print(f'ladder report: no finished legs under {args.docs_root}', file=sys.stderr)
        return EXIT_USAGE
    hardware = args.hardware or ladder_results.hardware(args.docs_root)
    written = ladder_report.write(ladder_report.build(rows, hardware), args.out)
    print(f'{len(rows)} legs; wrote ' + ', '.join(str(p) for p in written))
    return 0


def _cmd_set_precision(args: argparse.Namespace) -> int:
    try:
        status = admin.set_model_precision(args.model, args.precision)
    except admin.AdminError as exc:
        print(f'set-precision: {exc}', file=sys.stderr)
        return EXIT_PRECISION
    print(f'{args.model}: precision {args.precision} requested, {status}')
    if status == 'exporting':
        print(
            'the INT8 copy is not on disk yet; run scripts/ops/download-models.sh --int8',
            file=sys.stderr,
        )
        return EXIT_PRECISION
    return 0


def _cmd_check_precision(args: argparse.Namespace) -> int:
    try:
        served, pending = admin.model_precision(args.model)
    except admin.AdminError as exc:
        print(f'check-precision: {exc}', file=sys.stderr)
        return EXIT_PRECISION
    print(f'{args.model}: served at {served}, change pending: {pending}')
    return 0 if served == args.precision and not pending else EXIT_PRECISION


def _selection_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument('--models', help='comma-separated catalog ids (default: every model)')
    p.add_argument('--precisions', help='comma-separated: fp16, int8 (default: every precision)')
    p.add_argument('--diar-modes', help='comma-separated: cuda, cuda-fast (default: both)')
    p.add_argument('--set', help='comma-separated manifests (default: the AMI and ICSI sets)')
    p.add_argument('--docs-root', type=Path, default=DOCS_ROOT, help='where results are committed')


def register(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],
    add_run_flags: Callable[[argparse.ArgumentParser], None],
    options: Callable[[argparse.Namespace], run.Options],
) -> None:
    """Add the ``ladder``, ``set-precision`` and ``check-precision`` commands to the driver."""
    ladder = sub.add_parser('ladder', help='every model with diarization on AMI and ICSI')
    inner = ladder.add_subparsers(dest='ladder_command', required=True)
    p = inner.add_parser('plan', help='the legs, their state and the time they should take')
    _selection_flags(p)
    p.add_argument(
        '--rtfx-table', type=Path, help='JSON of known speeds: leg id, id:precision or id'
    )
    p.set_defaults(func=_cmd_plan)
    p = inner.add_parser('run', help='run the legs not yet scored, one at a time')
    _selection_flags(p)
    add_run_flags(p)
    p.add_argument('--limit', type=int, help='run at most this many legs')
    p.add_argument(
        '--models-dir',
        type=Path,
        help='the main engine models root holding the INT8 exports (default: the main cache)',
    )
    p.add_argument('--force', action='store_true', help='run legs that already have results too')
    p.set_defaults(func=lambda a: _cmd_run(a, options))
    p = inner.add_parser('report', help='rankings, card-size view and charts from the results')
    p.add_argument('--docs-root', type=Path, default=DOCS_ROOT)
    p.add_argument('--out', type=Path, default=DOCS_ROOT / 'report')
    p.add_argument('--hardware', help='the card named in the report (default: from the run files)')
    p.set_defaults(func=_cmd_report)
    for name, func, help_text in (
        ('set-precision', _cmd_set_precision, 'serve a Whisper model at a precision (admin API)'),
        ('check-precision', _cmd_check_precision, 'fail unless the model is served at it'),
    ):
        p = sub.add_parser(name, help=help_text + ' (stack via COMPOSE_PROJECT_NAME)')
        p.add_argument('--model', required=True, help='catalog id')
        p.add_argument('--precision', required=True, choices=('fp16', 'int8'))
        p.set_defaults(func=func)
