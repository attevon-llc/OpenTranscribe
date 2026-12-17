#!/usr/bin/env python3
"""Ratchet guard: frontend dead code (knip) and import cycles (madge).

Runs ``npx knip --reporter json`` and ``npm run cycles`` in ``frontend/`` and compares them with
two baselines that can only shrink:

* ``scripts/guards/baselines/knip.txt`` keyed ``type::path::symbol`` (``type`` is knip's issue
  category: ``exports``, ``types``, ``files``, ``dependencies`` ...), value = occurrences.
* ``scripts/guards/baselines/madge_cycles.txt`` keyed ``cycle::a > b > ...``, value 1. The chain
  is rotated to start at its smallest module so the same cycle always has the same key.

``--production`` is the second run: knip in production mode (knip docs, "Production Mode") with
``frontend/knip.production.json``, reporting files, exports and types that only tests use. Production
mode reads only the ``entry`` and ``project`` patterns that end in ``!``, which ``frontend/knip.json``
has none of, so it needs its own config. Its findings ratchet against
``baselines/knip_production.txt`` (same key format), madge is not run, and the ``@internal`` tag,
which hides an export from production mode, fails the run instead of being an escape.

Both tools exit non-zero when they find something, so the exit code cannot tell findings from a
crash. The guard fails closed (exit 2) instead on: output that is not the expected shape, a
knip ``ERROR:`` line on stderr (knip then reports unrelated files as unused), a madge run
that prints neither a cycle list nor its all-clear line, or a ``svelte-kit sync`` that left no
``.svelte-kit/tsconfig.json`` (a git worktree, whose ``node_modules`` is a symlink: knip then
loads no config and reports false findings).

Usage::

    check_knip.py [--root DIR] [--baseline FILE] [--madge-baseline FILE]
    check_knip.py --knip-json PATH --madge-output PATH     # offline, for tests
    check_knip.py --production [--root DIR] [--baseline FILE] [--knip-json PATH]
    check_knip.py --tighten
    check_knip.py --write-baseline --reason TEXT [--cycle-reason TEXT] [--force]
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _baseline as bl

_HERE = Path(__file__).resolve().parent
_DEFAULT_BASELINE = _HERE / 'baselines' / 'knip.txt'
_DEFAULT_MADGE_BASELINE = _HERE / 'baselines' / 'madge_cycles.txt'
_DEFAULT_PRODUCTION_BASELINE = _HERE / 'baselines' / 'knip_production.txt'
_PRODUCTION_CONFIG = 'knip.production.json'
_INTERNAL_TAG = re.compile(r'@internal\b')
_SOURCE_SUFFIXES = ('.ts', '.js', '.svelte')
_TOOL_TIMEOUT_SECONDS = 600
_CYCLE_LINE = re.compile(r'^\s*\d+\)\s+(?P<chain>.+?)\s*$')
_ALL_CLEAR = 'No circular dependency found'
_NON_ISSUE_KEYS = frozenset({'file'})


def _symbol(item: object) -> str:
    if isinstance(item, dict) and isinstance(item.get('name'), str):
        name: str = item['name']
        return name
    if isinstance(item, list):  # knip "duplicates": a group of names exporting the same thing
        return '|'.join(_symbol(i) for i in item)
    msg = f'unrecognised knip issue item: {item!r}'
    raise bl.ScanError(msg)


def parse_knip(text: str) -> dict[str, int]:
    """Findings from knip's JSON reporter as ``type::path::symbol`` -> occurrences."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        msg = f'knip output is not JSON ({exc})'
        raise bl.ScanError(msg) from None
    issues = data.get('issues') if isinstance(data, dict) else None
    if not isinstance(issues, list):
        msg = 'knip JSON has no "issues" list'
        raise bl.ScanError(msg)
    findings: dict[str, int] = {}
    for record in issues:
        if not isinstance(record, dict) or not isinstance(record.get('file'), str):
            msg = f'unrecognised knip issue record: {str(record)[:120]!r}'
            raise bl.ScanError(msg)
        for kind, items in record.items():
            if kind in _NON_ISSUE_KEYS or not isinstance(items, list):
                continue
            for item in items:
                key = f'{kind}::{record["file"]}::{_symbol(item)}'
                findings[key] = findings.get(key, 0) + 1
    return findings


def normalise_cycle(chain: str) -> str:
    """``b > c > a`` -> ``a > b > c``-rotation starting at the smallest module."""
    nodes = [n.strip() for n in chain.split('>') if n.strip()]
    if not nodes:
        msg = f'empty madge cycle: {chain!r}'
        raise bl.ScanError(msg)
    start = nodes.index(min(nodes))
    return ' > '.join(nodes[start:] + nodes[:start])


def parse_madge(text: str) -> dict[str, int]:
    """Cycles from ``madge --circular`` output as ``cycle::<chain>`` -> 1."""
    cycles: dict[str, int] = {}
    for line in text.splitlines():
        match = _CYCLE_LINE.match(line)
        if match:
            cycles[f'cycle::{normalise_cycle(match["chain"])}'] = 1
    if not cycles and _ALL_CLEAR not in text:
        msg = 'madge printed neither a cycle list nor its all-clear line (tool crash?)'
        raise bl.ScanError(msg)
    return cycles


def _run(argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            argv,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=_TOOL_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        msg = f'cannot run {" ".join(argv)}: {exc}'
        raise bl.ScanError(msg) from None


def require_synced_tsconfig(frontend: Path) -> None:
    """Fail closed when ``svelte-kit sync`` left no ``.svelte-kit/tsconfig.json``.

    The vite and vitest configs extend that file. Without it knip loads none of them and reports
    every test file, route type and export as unused (983 findings in a git worktree, whose
    ``frontend/node_modules`` is a symlink to the main checkout's: sync exits 0 there and writes
    no tsconfig). A run in that state is not a measurement, so refuse it the way the svelte-check
    ratchets do.
    """
    tsconfig = frontend / '.svelte-kit' / 'tsconfig.json'
    if tsconfig.is_file():
        return
    modules = frontend / 'node_modules'
    cause = (
        f' (node_modules is a symlink to {modules.resolve()}, which sync cannot resolve through)'
        if modules.is_symlink()
        else ''
    )
    msg = (
        f'`svelte-kit sync` wrote no {tsconfig.relative_to(frontend.parent)}{cause}, so knip '
        'would report findings that are not in the source. This run is not a measurement: run '
        'the guard in the checkout that owns node_modules (the main checkout, or the '
        "coordinator's wave), or use --knip-json with a report made there."
    )
    raise bl.ScanError(msg)


def run_knip(frontend: Path, *, production: bool = False, sync: bool = True) -> str:
    # ``production`` runs knip with the test-exclusion config; the default is the full-tree run.
    # Generates .svelte-kit/tsconfig.json, which the vite/vitest configs extend; without it knip
    # cannot load them and reports every test file as unused.
    if sync:
        result = _run(['npx', '--no-install', 'svelte-kit', 'sync'], frontend)
        if result.returncode != 0:
            msg = f'svelte-kit sync failed ({result.returncode}): {result.stderr.strip()[:300]}'
            raise bl.ScanError(msg)
        require_synced_tsconfig(frontend)
    mode = (
        ['--production', '--config', _PRODUCTION_CONFIG, '--include', 'files,exports,types']
        if production
        else []
    )
    cache = '../.cache/knip-production' if production else '../.cache/knip'
    proc = _run(
        [
            'npx',
            '--no-install',
            'knip',
            *mode,
            '--reporter',
            'json',
            '--cache',
            '--cache-location',
            cache,
        ],
        frontend,
    )
    errors = [line for line in proc.stderr.splitlines() if line.startswith('ERROR')]
    if errors:
        msg = 'knip reported errors: ' + '; '.join(errors[:3])
        raise bl.ScanError(msg)
    return proc.stdout


def run_madge(frontend: Path) -> str:
    proc = _run(['npm', 'run', 'cycles'], frontend)
    return proc.stdout + proc.stderr


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding='utf-8')
    except OSError as exc:
        msg = f'cannot read {path}: {exc}'
        raise bl.ScanError(msg) from None


def internal_tags(frontend: Path) -> dict[str, int]:
    """Files under ``src`` that carry ``@internal``: that tag hides an export from production mode."""
    src = frontend / 'src'
    if not src.is_dir():
        msg = f'{src} is missing; wrong --root?'
        raise bl.ScanError(msg)
    found: dict[str, int] = {}
    for path in sorted(src.rglob('*')):
        if path.suffix in _SOURCE_SUFFIXES and path.is_file():
            hits = len(_INTERNAL_TAG.findall(_read(path)))
            if hits:
                found[path.relative_to(frontend).as_posix()] = hits
    return found


def _run_production(args: argparse.Namespace, frontend: Path) -> int:
    """The ``--production`` flow: test-only exports and files against their own baseline."""
    tags = internal_tags(frontend)
    if tags:
        for file, hits in tags.items():
            print(f'{file}: {hits} @internal tag(s) hide an export from production mode')
        print('remove the tag; delete the export or use it from production code', file=sys.stderr)
        return 1
    text = _read(args.knip_json) if args.knip_json else run_knip(frontend, production=True)
    current = parse_knip(text)
    if args.write_baseline:
        written: int = bl.run_write_baseline(args, args.baseline, current)
        return written
    baseline = bl.load_baseline(args, args.baseline)
    if args.tighten:
        print(
            f'{args.baseline.name}: tightened {bl.tighten(args.baseline, current, baseline)} line(s)'
        )
        baseline = bl.load_baseline(args, args.baseline)
    errors = bl.compare(current, baseline, unit='finding(s)')
    for line in errors:
        print(line)
    if errors:
        print(f'{len(errors)} knip production ratchet violation(s)', file=sys.stderr)
        return 1
    print(f'ok: {len(current)} test-only finding(s), all baselined')
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--root', type=Path, default=None, help='repo root (default: auto)')
    parser.add_argument('--baseline', type=Path, default=None, help='knip baseline')
    parser.add_argument('--madge-baseline', type=Path, default=_DEFAULT_MADGE_BASELINE)
    parser.add_argument('--knip-json', type=Path, default=None, help='use this knip output')
    parser.add_argument('--madge-output', type=Path, default=None, help='use this madge output')
    parser.add_argument('--tighten', action='store_true', help='lower or drop baseline entries')
    parser.add_argument(
        '--production',
        action='store_true',
        help='run knip in production mode (test-only exports and files); own baseline',
    )
    parser.add_argument('--cycle-reason', default='', help='reason for cycles (default: --reason)')
    bl.add_baseline_args(parser)
    args = bl.parse_guard_args(parser, argv)
    if args.baseline is None:
        args.baseline = _DEFAULT_PRODUCTION_BASELINE if args.production else _DEFAULT_BASELINE
    try:

        def frontend_dir() -> Path:
            root: Path = args.root or bl.find_root(_HERE, ('frontend/package.json',))
            return root / 'frontend'

        if args.production:
            return _run_production(args, frontend_dir())
        knip_text = _read(args.knip_json) if args.knip_json else run_knip(frontend_dir())
        madge_text = _read(args.madge_output) if args.madge_output else run_madge(frontend_dir())
        knip = parse_knip(knip_text)
        cycles = parse_madge(madge_text)
        pairs = ((args.baseline, knip), (args.madge_baseline, cycles))
        if args.write_baseline:
            code: int = bl.run_write_baseline(args, args.baseline, knip)
            if code:
                return code
            args.reason = args.cycle_reason or args.reason
            written: int = bl.run_write_baseline(args, args.madge_baseline, cycles)
            return written
        errors: list[str] = []
        for path, current in pairs:
            baseline = bl.load_baseline(args, path)
            if args.tighten:
                print(f'{path.name}: tightened {bl.tighten(path, current, baseline)} line(s)')
                baseline = bl.load_baseline(args, path)
            errors += bl.compare(current, baseline, unit='finding(s)')
    except (bl.ScanError, ValueError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    for line in errors:
        print(line)
    if errors:
        print(f'{len(errors)} knip/madge ratchet violation(s)', file=sys.stderr)
        return 1
    print(f'ok: {len(knip)} knip finding(s), {len(cycles)} cycle(s), all baselined')
    return 0


if __name__ == '__main__':
    sys.exit(main())
