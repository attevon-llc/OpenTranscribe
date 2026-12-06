#!/usr/bin/env python3
"""Ratchet guard: ``buf lint`` findings over ``engine/proto`` may not grow.

``buf lint`` (STANDARD rules, configured in ``engine/proto/buf.yaml``) is the Protobuf linter of
https://buf.build/docs/lint/. The ot-engine contract predates it and breaks four naming rules
(``SERVICE_SUFFIX``, ``RPC_REQUEST_STANDARD_NAME``, ``RPC_RESPONSE_STANDARD_NAME``,
``RPC_REQUEST_RESPONSE_UNIQUE``). Fixing them renames wire-level service and message names, a
breaking change of contract v1 that touches the Python stubs, the Rust server and every client, so
the existing findings are frozen in ``baselines/buf_lint.txt`` and a NEW finding (a new service,
RPC or message that breaks a rule) fails. ``buf:lint:ignore`` comments and ``ignore_only`` in
buf.yaml are deliberately not used: they would also hide the next finding of the same rule.

Key: ``path::RULE::message`` (no line numbers, so an unrelated edit never moves a key); value:
how many times buf reported it. The baseline only shrinks (``--tighten``). A missing ``buf``, a
version other than the pin, or output that is not buf's JSON exits 2: never a silent pass.

Usage::

    check_buf_lint.py [--root DIR] [--baseline FILE]
    check_buf_lint.py --tighten
    check_buf_lint.py --write-baseline --reason TEXT [--force]
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _baseline as bl

_HERE = Path(__file__).resolve()
MODULE = 'engine/proto'
#: The buf release pinned by .pre-commit-config.yaml (the hook installs exactly this one).
PINNED_BUF = '1.76.0'


def buf_version(buf: str) -> str:
    """Return the version string printed by ``buf --version``."""
    proc = subprocess.run(  # fixed argv  # nosec B603
        [buf, '--version'], capture_output=True, text=True, check=False
    )
    return proc.stdout.strip()


def parse(output: str) -> dict[str, int]:
    """Count ``path::RULE::message`` keys in buf's ``--error-format=json`` output (one object a line)."""
    counts: Counter[str] = Counter()
    for raw in output.splitlines():
        if not raw.strip():
            continue
        try:
            finding = json.loads(raw)
            key = f'{finding["path"]}::{finding["type"]}::{finding["message"]}'
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            msg = f'buf produced output that is not a lint finding: {raw!r} ({exc})'
            raise bl.ScanError(msg) from exc
        counts[key] += 1
    return dict(counts)


def scan(root: Path, buf: str = 'buf') -> dict[str, int]:
    """Run ``buf lint`` over the contract module and return the keyed finding counts."""
    if shutil.which(buf) is None:
        msg = (
            f'{buf} is not on PATH (the buf-lint-ratchet pre-commit hook installs buf {PINNED_BUF})'
        )
        raise bl.ScanError(msg)
    found = buf_version(buf)
    if found != PINNED_BUF:
        msg = f'buf {PINNED_BUF} required, got {found!r}'
        raise bl.ScanError(msg)
    if not (root / MODULE / 'buf.yaml').is_file():
        msg = f'{MODULE}/buf.yaml is missing under {root}'
        raise bl.ScanError(msg)
    proc = subprocess.run(  # fixed argv  # nosec B603
        [buf, 'lint', '--error-format=json', MODULE],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode not in (0, 100):
        msg = f'buf lint failed (exit {proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}'
        raise bl.ScanError(msg)
    return parse(proc.stdout)


def main(argv: list[str] | None = None) -> int:
    """Run the guard and return its exit code (0 clean, 1 findings, 2 unusable input)."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--root', type=Path, default=None, help='repository root (default: found)')
    parser.add_argument('--baseline', type=Path, default=None, help='baseline file')
    parser.add_argument('--tighten', action='store_true', help='lower values / drop stale entries')
    bl.add_baseline_args(parser)
    args = parser.parse_args(argv)
    try:
        root = args.root or bl.find_root(_HERE, (f'{MODULE}/buf.yaml',))
        baseline_path = args.baseline or (
            root / 'scripts' / 'guards' / 'baselines' / 'buf_lint.txt'
        )
        findings = scan(root)
        if args.write_baseline:
            written: int = bl.run_write_baseline(args, baseline_path, findings)
            return written
        baseline = bl.load(baseline_path)
    except (bl.ScanError, ValueError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    return bl.finish_ratchet(
        args,
        baseline_path,
        findings,
        baseline,
        unit='buf lint finding(s)',
        heading='buf lint findings in engine/proto beyond the baseline (fix the proto, do not baseline):',
        ok_message=f'buf lint: {sum(findings.values())} findings, all in the baseline',
    )


if __name__ == '__main__':
    sys.exit(main())
