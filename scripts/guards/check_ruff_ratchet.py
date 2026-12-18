#!/usr/bin/env python3
"""Guard: per-function complexity, per-file broad-except counts and rule-family counts may not grow.

Three ratchets over ``backend/app backend/scripts scripts backend/alembic`` (tests excluded), both read
from ruff run with ``--isolated --ignore-noqa`` so neither a config ignore nor a
``noqa`` comment can hide a finding:

* ``C901`` at 15: key ``path::qualname`` (``#2``, ``#3`` for a repeated qualname in one
  file, in source order), value = McCabe score. A function over 15 must be in
  ``baselines/complexity.txt``; it may not grow. The repo's own ``max-complexity``
  setting is deliberately left alone: this cap is stricter and independent of it.
* ``BLE001`` (broad ``except``): key ``path::qualname#n`` (the enclosing function or class, or
  ``<module>``; ``#n`` counts the handlers inside it in source order), value 1, in
  ``baselines/broad_except.txt``. Keyed per handler, so fixing one handler and adding another in
  the same file can no longer cancel out.

* Rule families that are not selected in ``pyproject.toml`` because findings are left
  (``RATCHETED_FAMILIES``): key ``path::CODE``, value = findings of that rule in that file, in
  ``baselines/ruff_families.txt``. Unlike the two above this scan reads the repo's ruff
  configuration (so a per-file ignore with a written reason shapes the count) but still ignores
  ``noqa``; it also covers ``tools/engine-spikes`` and ``.claude/skills`` (the ruff hook's scope)
  and skips ``backend/alembic/versions`` (released history, never rewritten). A family leaves the
  list when its baseline reaches zero, and is then selected in ``pyproject.toml``.

Baselines can only shrink (see ``_baseline.py``); ``--tighten`` lowers them and
``--write-baseline --reason TEXT`` creates them. Any ruff failure, a version other than
the pinned one, or an unparsable file fails closed (exit 2).
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _baseline

REPO_ROOT = Path(__file__).resolve().parents[2]
BASELINES = REPO_ROOT / 'scripts' / 'guards' / 'baselines'
TARGETS = ('backend/app', 'backend/scripts', 'scripts', 'backend/alembic')
# Where the family ratchet also looks: the rest of the ruff hook's scope. Missing ones are skipped
# (a scratch tree in a test has none); TARGETS above still fail closed on a wrong root.
FAMILY_EXTRA_TARGETS = ('tools/engine-spikes', '.claude/skills')
FAMILY_EXCLUDES = ('backend/alembic/versions',)
# family -> path prefixes it is counted under (None = every scanned path). `S` is selected in
# backend/pyproject.toml already, so only the trees without it are counted here.
RATCHETED_FAMILIES: dict[str, tuple[str, ...] | None] = {
    'DTZ': None,  # flake8-datetimez
    'ERA': None,  # eradicate: commented-out code
    'PERF': None,  # perflint
    'PTH': None,  # flake8-use-pathlib
    'S': ('scripts/', 'tools/', '.claude/'),  # flake8-bandit
}
# Ignored for the whole family scan, as in backend/pyproject.toml and the bandit skips.
FAMILY_IGNORES = (
    'S101',
)  # assert: narrows types and is the point of tests; bandit B101 is skipped too
PINNED_RUFF = '0.17.6'
MAX_COMPLEXITY = 15
_CODE = re.compile(r'[A-Z]+')
_SCORE = re.compile(r'`(?P<name>[^`]+)` is too complex \((?P<score>\d+) >')


def _ruff(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # nosec B603 -- fixed argv, our own interpreter
        [sys.executable, '-m', 'ruff', *args],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )


def check_ruff_version(root: Path) -> None:
    """Raise ``ScanError`` unless the ruff in use is exactly the pinned version."""
    proc = _ruff(root, '--version')
    found = proc.stdout.strip()
    if proc.returncode != 0 or found != f'ruff {PINNED_RUFF}':
        msg = f'ruff {PINNED_RUFF} required, got {found or proc.stderr.strip()!r}'
        raise _baseline.ScanError(msg)


def run_ruff(root: Path, *rule_args: str) -> list[dict[str, object]]:
    """Run ruff over the targets; raise ``ScanError`` on a crash or an unparsable file."""
    for target in TARGETS:
        if not (root / target).is_dir():
            msg = f'scan target {target} is missing under {root}'
            raise _baseline.ScanError(msg)
    proc = _ruff(
        root,
        'check',
        '--isolated',
        '--ignore-noqa',
        '--no-cache',
        '--output-format',
        'json',
        *rule_args,
        *TARGETS,
    )
    if proc.returncode not in (0, 1):
        msg = f'ruff failed (exit {proc.returncode}): {proc.stderr.strip()}'
        raise _baseline.ScanError(msg)
    try:
        diagnostics: list[dict[str, object]] = json.loads(proc.stdout or '[]')
    except json.JSONDecodeError as exc:
        msg = f'ruff produced unreadable output: {exc}'
        raise _baseline.ScanError(msg) from exc
    syntax = [d for d in diagnostics if d.get('code') in (None, 'invalid-syntax')]
    if syntax:
        names = ', '.join(sorted({str(d['filename']) for d in syntax}))
        msg = f'ruff could not parse: {names}'
        raise _baseline.ScanError(msg)
    return diagnostics


def _row(diagnostic: dict[str, object]) -> int:
    """Start line of a ruff JSON diagnostic; fails closed on an unexpected shape."""
    location = diagnostic.get('location')
    if not isinstance(location, dict) or not isinstance(location.get('row'), int):
        msg = f'ruff diagnostic without a location row: {diagnostic!r}'
        raise _baseline.ScanError(msg)
    return int(location['row'])


def _rel(root: Path, filename: object) -> str:
    return Path(str(filename)).resolve().relative_to(root.resolve()).as_posix()


def _qualnames(path: Path) -> dict[tuple[int, str], str]:
    """Map ``(def line, bare name)`` to the dotted qualified name for every function."""
    tree = ast.parse(path.read_text(encoding='utf-8'))
    found: dict[tuple[int, str], str] = {}

    def walk(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                walk(child, f'{prefix}{child.name}.')
            elif isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                found[(child.lineno, child.name)] = f'{prefix}{child.name}'
                walk(child, f'{prefix}{child.name}.<locals>.')
            else:
                walk(child, prefix)

    walk(tree, '')
    return found


def complexity_violations(root: Path) -> dict[str, int]:
    """Count functions over the complexity limit per file."""
    rows = run_ruff(
        root,
        '--select',
        'C901',
        '--config',
        f'lint.mccabe.max-complexity={MAX_COMPLEXITY}',
    )
    rows.sort(key=lambda d: (str(d['filename']), _row(d)))
    names: dict[str, dict[tuple[int, str], str]] = {}
    found: dict[str, int] = {}
    for d in rows:
        match = _SCORE.search(str(d['message']))
        if match is None:
            msg = f'unrecognised C901 message: {d["message"]!r}'
            raise _baseline.ScanError(msg)
        filename = str(d['filename'])
        if filename not in names:
            names[filename] = _qualnames(Path(filename))
        row = _row(d)
        qual = names[filename].get((row, match['name']), match['name'])
        base = f'{_rel(root, filename)}::{qual}'
        key, n = base, 1
        while key in found:
            n += 1
            key = f'{base}#{n}'
        found[key] = int(match['score'])
    return found


def _scopes(path: Path) -> list[tuple[int, int, str]]:
    """``(first line, last line, dotted name)`` of every function and class in ``path``."""
    tree = ast.parse(path.read_text(encoding='utf-8'))
    found: list[tuple[int, int, str]] = []

    def walk(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
                name = f'{prefix}{child.name}'
                found.append((child.lineno, child.end_lineno or child.lineno, name))
                inner = '.<locals>.' if not isinstance(child, ast.ClassDef) else '.'
                walk(child, f'{name}{inner}')
            else:
                walk(child, prefix)

    walk(tree, '')
    return found


def broad_except_keys(root: Path) -> dict[str, int]:
    """One entry per BLE001 handler: ``path::qualname#n`` -> 1."""
    rows = run_ruff(root, '--select', 'BLE001')
    rows.sort(key=lambda d: (str(d['filename']), _row(d)))
    scopes: dict[str, list[tuple[int, int, str]]] = {}
    seen: dict[str, int] = {}
    found: dict[str, int] = {}
    for d in rows:
        filename = str(d['filename'])
        if filename not in scopes:
            scopes[filename] = _scopes(Path(filename))
        row = _row(d)
        containing = [sc for sc in scopes[filename] if sc[0] <= row <= sc[1]]
        qual = max(containing, key=lambda sc: sc[0])[2] if containing else '<module>'
        base = f'{_rel(root, filename)}::{qual}'
        seen[base] = seen.get(base, 0) + 1
        found[f'{base}#{seen[base]}'] = 1
    return found


def family_counts(root: Path) -> dict[str, int]:
    """``path::CODE`` -> findings, for every ratcheted family inside its scope."""
    targets = [*TARGETS, *(t for t in FAMILY_EXTRA_TARGETS if (root / t).is_dir())]
    proc = _ruff(
        root,
        'check',
        '--ignore-noqa',
        '--no-cache',
        '--output-format',
        'json',
        '--extend-select',
        ','.join(RATCHETED_FAMILIES),
        '--ignore',
        ','.join(FAMILY_IGNORES),
        *(arg for ex in FAMILY_EXCLUDES for arg in ('--extend-exclude', ex)),
        *targets,
    )
    if proc.returncode not in (0, 1):
        msg = f'ruff failed (exit {proc.returncode}): {proc.stderr.strip()}'
        raise _baseline.ScanError(msg)
    try:
        diagnostics: list[dict[str, object]] = json.loads(proc.stdout or '[]')
    except json.JSONDecodeError as exc:
        msg = f'ruff produced unreadable output: {exc}'
        raise _baseline.ScanError(msg) from exc
    found: dict[str, int] = {}
    for d in diagnostics:
        code = d.get('code')
        if code is None:
            msg = f'ruff could not parse: {d.get("filename")}'
            raise _baseline.ScanError(msg)
        match = _CODE.match(str(code))
        family = match.group() if match else ''
        if family not in RATCHETED_FAMILIES:
            continue
        rel = _rel(root, d['filename'])
        scope = RATCHETED_FAMILIES[family]
        if scope is not None and not rel.startswith(scope):
            continue
        key = f'{rel}::{code}'
        found[key] = found.get(key, 0) + 1
    return found


def main(argv: list[str] | None = None) -> int:
    """Check ruff findings and complexity against the baselines."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--complexity-baseline', type=Path, default=BASELINES / 'complexity.txt')
    parser.add_argument(
        '--broad-except-baseline', type=Path, default=BASELINES / 'broad_except.txt'
    )
    parser.add_argument('--families-baseline', type=Path, default=BASELINES / 'ruff_families.txt')
    parser.add_argument('--tighten', action='store_true', help='Lower baseline values, drop stale.')
    parser.add_argument('--root', type=Path, default=REPO_ROOT)
    _baseline.add_baseline_args(parser)
    parser.add_argument(
        '--only',
        choices=('complexity', 'broad_except', 'families'),
        help='with --write-baseline: write just this baseline (each needs its own reason)',
    )
    args = _baseline.parse_guard_args(parser, argv)

    try:
        check_ruff_version(args.root)
        complexity = complexity_violations(args.root)
        broad = broad_except_keys(args.root)
        families = family_counts(args.root)
    except (_baseline.ScanError, SyntaxError, OSError) as exc:
        sys.stderr.write(f'ERROR: {exc}\n')
        return 2

    if args.write_baseline:
        targets = {
            'complexity': (args.complexity_baseline, complexity),
            'broad_except': (args.broad_except_baseline, broad),
            'families': (args.families_baseline, families),
        }
        code = 0
        for name, (path, findings) in targets.items():
            if args.only in (None, name):
                code = code or _baseline.run_write_baseline(args, path, findings)
        return code

    errors: list[str] = []
    for label, current, path, unit in (
        ('complexity above 15', complexity, args.complexity_baseline, 'CC'),
        ('broad except', broad, args.broad_except_baseline, 'handler(s)'),
        ('rule family', families, args.families_baseline, 'finding(s)'),
    ):
        try:
            baseline = _baseline.load_baseline(args, path)
        except ValueError as exc:
            sys.stderr.write(f'ERROR: {exc}\n')
            return 2
        found = _baseline.compare(current, baseline, unit=unit)
        if args.tighten:
            changed = _baseline.tighten(path, current, baseline) if path.exists() else 0
            sys.stderr.write(f'tightened {changed} line(s) in {path.name}\n')
            found = [e for e in found if 'new violation' in e or 'grew past' in e]
        errors += [f'[{label}] {e}' for e in found]

    if errors:
        sys.stderr.write(
            'ERROR: complexity / broad-except / rule-family ratchet failed. Decompose the '
            'function, catch the specific exception or fix the finding; the baselines only '
            'shrink.\n'
        )
        for e in errors:
            sys.stderr.write(f'  {e}\n')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
