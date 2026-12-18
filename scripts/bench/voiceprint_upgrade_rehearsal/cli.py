"""Entry point behind scripts/bench/voiceprint-upgrade-rehearsal.sh (see its header for the workflow)."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import compare, inline_cosine, ops, seeding, snapshot
from .runner import Runner
from .stack import Stack

REPO = Path(__file__).resolve().parents[3]
OLD_TAG = 'v0.7.0'


def _fresh(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        '--fresh', required=True, metavar='NAME', help="the rehearsal's --fresh deployment name"
    )
    p.add_argument(
        '--dry-run', action='store_true', help='print every command and request; run nothing'
    )


def _stack_options(p: argparse.ArgumentParser) -> None:
    p.add_argument('--port-offset', type=int, default=0)
    p.add_argument(
        '--gpu-device',
        type=int,
        default=1,
        help='GPU for the stack (default: %(default)s; never 0)',
    )


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser with one subcommand per rehearsal step."""
    parser = argparse.ArgumentParser(prog='voiceprint-upgrade-rehearsal.sh', description=__doc__)
    sub = parser.add_subparsers(dest='cmd', required=True)

    p = sub.add_parser(
        'seed-copy', help='copy the live library into a fresh stack (read-only on live)'
    )
    _fresh(p)
    _stack_options(p)
    p.add_argument('--from-live', action='store_true', required=True)
    p.add_argument(
        '--from-version',
        default=OLD_TAG,
        help='version the fresh stack starts on (default: %(default)s)',
    )
    p.add_argument('--bucket', default='opentranscribe')
    p.add_argument(
        '--backup-file', help='the dump `./opentr.sh backup` wrote (default: printed by that step)'
    )

    p = sub.add_parser(
        'seed-corpus', help='upload AMI+ICSI to a v0.7.0 fresh stack and name some speakers'
    )
    _fresh(p)
    _stack_options(p)
    p.add_argument('--hours', type=float, required=True)
    p.add_argument('--from-version', default=OLD_TAG)
    p.add_argument('--wait-s', type=int, default=7200, help='bound per upload')

    p = sub.add_parser(
        'upgrade', help='start the seeded stack on the v0.8.0 images already built (no build)'
    )
    _fresh(p)
    _stack_options(p)

    p = sub.add_parser('make-v3', help='turn a seeded v4 copy into a v3 one (synthetic vectors)')
    _fresh(p)
    p.add_argument('--seed', default='ge-v3', help='RNG seed for the synthetic vectors')

    p = sub.add_parser('snapshot', help='record names, links, reviews, items and indices')
    _fresh(p)
    snapshot.add_arguments(p)

    p = sub.add_parser('measure', help='poll the run (throughput) or time the interactive probe')
    _fresh(p)
    ops.add_measure_arguments(p)

    p = sub.add_parser('force-stop', help='restart a container through opentr.sh (never a signal)')
    _fresh(p)
    ops.add_force_stop_arguments(p)

    p = sub.add_parser(
        'inline-cosine', help='migrated vs inline centroid cosine over <=20 files (GE-4)'
    )
    _fresh(p)
    inline_cosine.add_arguments(p)

    p = sub.add_parser('compare', help='the GE assertions as an exit code')
    compare.add_arguments(p)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the chosen rehearsal step and return its exit code."""
    args = build_parser().parse_args(argv)
    if args.cmd == 'compare':
        return compare.run(args)
    rn = Runner(dry_run=args.dry_run, repo=REPO)
    stack = Stack(args.fresh, REPO)
    handlers: dict[str, Callable[[Runner, Stack, Any], int]] = {
        'seed-copy': seeding.seed_copy,
        'seed-corpus': seeding.seed_corpus,
        'upgrade': seeding.upgrade,
        'make-v3': seeding.make_v3,
        'snapshot': snapshot.run,
        'measure': ops.measure,
        'force-stop': ops.force_stop,
        'inline-cosine': inline_cosine.run,
    }
    return handlers[args.cmd](rn, stack, args)


if __name__ == '__main__':
    sys.exit(main())
