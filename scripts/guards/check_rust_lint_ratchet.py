#!/usr/bin/env python3
"""Ratchet guard: rustc lints that have findings in ``engine/`` today may not gain new ones.

The engine workspace denies every lint it can in ``[workspace.lints]`` (engine/Cargo.toml). A lint
that still has findings cannot be denied without a blanket allow, so it is counted here instead:
``cargo clippy --workspace --all-targets`` is run with the ratcheted lints at warn level and the
unique findings are counted per ``crate::lint`` (a lib and its test target report the same span
twice; one span counts once). The counts are compared with ``baselines/rust_lints.txt`` and may
only shrink, like every baseline in ``_baseline.py``. The ``engine/kernels`` sources are never
counted: their text is pinned by ``cargo xtask kernels check``.

Ratcheted lints (``LINTS``): ``missing_debug_implementations`` (a public type nothing can print
in a log or a failed assertion). Add a lint here only with its baseline, in one commit.

Runs from the repo root; build output goes to ``$CARGO_TARGET_DIR`` (default
``.claude/tmp/cargo-target/hooks``, the directory ``scripts/engine-cargo-hook.sh`` uses, so the
engine gates and this guard share their compiled dependencies). Any cargo failure other than lint
output, or output that is not cargo's JSON, exits 2: never a silent pass.

Usage::

    check_rust_lint_ratchet.py [--root DIR] [--baseline FILE]
    check_rust_lint_ratchet.py --tighten
    check_rust_lint_ratchet.py --write-baseline --reason TEXT [--force]
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _baseline as bl

_HERE = Path(__file__).resolve()
LINTS = ('missing_debug_implementations',)
#: Source paths whose text is pinned elsewhere; a finding there is never counted.
PINNED_PREFIXES = ('kernels/',)


def parse(stdout: str) -> dict[str, int]:
    """Count unique ``crate::lint`` findings in ``cargo --message-format=json`` output."""
    seen: set[tuple[str, int, int, str]] = set()
    counts: dict[str, int] = {}
    for raw in stdout.splitlines():
        if not raw.startswith('{'):
            continue
        try:
            message = json.loads(raw)
        except json.JSONDecodeError as exc:
            msg = f'cargo produced unreadable JSON: {exc}'
            raise bl.ScanError(msg) from exc
        if message.get('reason') != 'compiler-message':
            continue
        diagnostic = message['message']
        code = (diagnostic.get('code') or {}).get('code')
        if code not in LINTS:
            continue
        primary = next((s for s in diagnostic['spans'] if s['is_primary']), None)
        if primary is None:
            msg = f'{code} finding without a primary span: {diagnostic["message"]!r}'
            raise bl.ScanError(msg)
        path = str(primary['file_name'])
        if path.startswith('/') or any(p in path for p in PINNED_PREFIXES):
            continue
        key = (path, primary['line_start'], primary['column_start'], code)
        if key in seen:
            continue
        seen.add(key)
        crate = path.split('/')[1] if path.startswith('crates/') else path.split('/')[0]
        name = f'{crate}::{code}'
        counts[name] = counts.get(name, 0) + 1
    return counts


def scan(root: Path) -> dict[str, int]:
    """Run clippy over the engine workspace with the ratcheted lints on and count findings."""
    engine = root / 'engine'
    if not (engine / 'Cargo.toml').is_file():
        msg = f'{engine}/Cargo.toml is missing; pass --root explicitly'
        raise bl.ScanError(msg)
    env = dict(os.environ)
    env.setdefault('CARGO_TARGET_DIR', str(root / '.claude' / 'tmp' / 'cargo-target' / 'hooks'))
    command = [
        'cargo',
        'clippy',
        '--workspace',
        '--all-targets',
        '--locked',
        '--message-format=json',
        '--',
        *(f'-Wclippy::{lint}' if lint.startswith('clippy::') else f'-W{lint}' for lint in LINTS),
    ]
    proc = subprocess.run(  # fixed argv  # nosec B603 B607
        command, cwd=engine, env=env, capture_output=True, text=True, check=False
    )
    if proc.returncode != 0:
        msg = f'cargo clippy failed (exit {proc.returncode}): {proc.stderr.strip()[-600:]}'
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
        root = args.root or bl.find_root(_HERE, ('engine/Cargo.toml',))
        baseline_path = args.baseline or (root / 'scripts/guards/baselines/rust_lints.txt')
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
        unit='finding(s)',
        heading='rustc lint findings beyond the baseline (fix them, do not baseline):',
        ok_message=f'rust lint ratchet: {sum(findings.values())} findings, all in the baseline',
    )


if __name__ == '__main__':
    sys.exit(main())
