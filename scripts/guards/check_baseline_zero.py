#!/usr/bin/env python3
"""A baseline that reached zero stays at zero.

``scripts/guards/baselines/ZERO`` lists, one file name per line, the ratchet baselines that are
empty and must stay empty (``#`` starts a comment). The list only grows: the change that empties
a baseline adds its name in the same commit. This guard fails when:

* a listed baseline has an entry (any line that is not blank and not a ``#`` comment);
* a listed baseline is missing (a guard reads a missing baseline as empty, so deleting the file
  would hide the next entry written to it);
* a name in ``ZERO`` is not a baseline file: not a bare ``*.txt`` name, ``ZERO`` itself, or
  listed twice.

Usage::

    check_baseline_zero.py [--root DIR]

Exit codes: 0 clean, 1 a finding, 2 unusable input (no ``ZERO`` file).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
BASELINES = Path('scripts') / 'guards' / 'baselines'
LIST_NAME = 'ZERO'


def listed_names(text: str) -> list[str]:
    """The file names in a ``ZERO`` list, comments and blank lines dropped."""
    names = []
    for raw in text.splitlines():
        line = raw.split('#', 1)[0].strip()
        if line:
            names.append(line)
    return names


def entry_lines(text: str) -> list[int]:
    """Line numbers of the entries in a baseline: lines that are not blank or a comment."""
    return [
        number
        for number, raw in enumerate(text.splitlines(), start=1)
        if raw.strip() and not raw.lstrip().startswith('#')
    ]


def check(baselines: Path, names: list[str]) -> list[str]:
    """Every problem with ``names`` against the baseline directory ``baselines``."""
    problems: list[str] = []
    seen: set[str] = set()
    for name in names:
        where = f'{LIST_NAME}: {name}'
        if name in seen:
            problems.append(f'{where}: listed twice')
            continue
        seen.add(name)
        if name == LIST_NAME or '/' in name or not name.endswith('.txt'):
            problems.append(f'{where}: not a baseline file (a bare *.txt name in {BASELINES})')
            continue
        path = baselines / name
        if not path.is_file():
            problems.append(f'{where}: no such baseline; a reached-zero baseline is kept, empty')
            continue
        lines = entry_lines(path.read_text(encoding='utf-8'))
        if lines:
            shown = ', '.join(str(n) for n in lines[:5])
            problems.append(
                f'{BASELINES / name}: {len(lines)} entr{"y" if len(lines) == 1 else "ies"} '
                f'(line {shown}); this baseline reached zero and stays there: fix the finding'
            )
    return problems


def main(argv: list[str] | None = None) -> int:
    """Run the check; returns the exit code."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    parser.add_argument('--root', type=Path, default=REPO_ROOT, help='repository root')
    args = parser.parse_args(argv)
    baselines = args.root / BASELINES
    zero = baselines / LIST_NAME
    if not zero.is_file():
        print(f'baseline-zero: {zero} is missing', file=sys.stderr)
        return 2
    names = listed_names(zero.read_text(encoding='utf-8'))
    problems = check(baselines, names)
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        print(f'baseline-zero: {len(problems)} problem(s)', file=sys.stderr)
        return 1
    print(f'baseline-zero: {len(names)} baseline(s) at zero')
    return 0


if __name__ == '__main__':
    sys.exit(main())
