#!/usr/bin/env python3
"""Pre-commit guard: a README stays short and points to the docs site.

Budget: the root ``README.md`` at most 80 lines, every other tracked ``README*.md`` at most 60.
Lines between ``<!-- BEGIN GENERATED -->`` and ``<!-- END GENERATED -->`` (and between the
``CRATE MAP`` markers of ``engine/README.md``) are generated and not counted; a begin marker
without its end marker fails. ``docs/design/`` is out of scope (plans and history).

The baseline is ``path<TAB>lines<TAB>reason`` and can only shrink (see ``_baseline.py``).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _baseline
from check_file_size import tracked_files

REPO_ROOT = Path(__file__).resolve().parents[2]
BASELINE_PATH = REPO_ROOT / 'scripts' / 'guards' / 'baselines' / 'readme_budget.txt'
ROOT_BUDGET = 80
OTHER_BUDGET = 60
OUT_OF_SCOPE = ('docs/design/',)
MARKERS = (
    ('<!-- BEGIN GENERATED -->', '<!-- END GENERATED -->'),
    ('<!-- BEGIN CRATE MAP -->', '<!-- END CRATE MAP -->'),
)


def tracked_readmes(root: Path) -> list[str]:
    """Tracked ``README*.md`` files, minus the out-of-scope trees."""
    return [
        p
        for p in tracked_files(root)
        if p.rsplit('/', 1)[-1].startswith('README')
        and p.endswith('.md')
        and not p.startswith(OUT_OF_SCOPE)
    ]


def counted_lines(text: str) -> tuple[int, list[str]]:
    """Lines outside generated blocks, and the unclosed-marker problems found."""
    end_for = dict(MARKERS)
    counted = 0
    closing: str | None = None
    problems: list[str] = []
    for raw in text.splitlines():
        stripped = raw.strip()
        if closing is not None:
            if stripped == closing:
                closing = None
            continue
        if stripped in end_for:
            closing = end_for[stripped]
            continue
        counted += 1
    if closing is not None:
        problems.append(f'missing {closing}')
    return counted, problems


def scan(root: Path) -> tuple[dict[str, int], list[str]]:
    """``(violations by path, marker problems)``."""
    violations: dict[str, int] = {}
    problems: list[str] = []
    for rel in tracked_readmes(root):
        try:
            text = (root / rel).read_text(encoding='utf-8')
        except FileNotFoundError:
            continue
        except OSError as exc:
            msg = f'cannot read {rel}: {exc}'
            raise _baseline.ScanError(msg) from exc
        n, bad = counted_lines(text)
        problems.extend(f'{rel}: {p}' for p in bad)
        if n > (ROOT_BUDGET if rel == 'README.md' else OTHER_BUDGET):
            violations[rel] = n
    return violations, problems


def main(argv: list[str] | None = None) -> int:
    """Check README line budgets against the baseline."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', type=Path, default=None)
    parser.add_argument('--tighten', action='store_true', help='Lower baseline values, drop stale.')
    parser.add_argument('--root', type=Path, default=REPO_ROOT)
    _baseline.add_baseline_args(parser)
    args = _baseline.parse_guard_args(parser, argv)
    if args.baseline is None:
        args.baseline = args.root / BASELINE_PATH.relative_to(REPO_ROOT)
    try:
        violations, problems = scan(args.root)
        if args.write_baseline:
            written: int = _baseline.run_write_baseline(args, args.baseline, violations)
            return written
        baseline = _baseline.load_baseline(args, args.baseline)
    except (_baseline.ScanError, ValueError) as exc:
        sys.stderr.write(f'error: {exc}\n')
        return 2
    errors = problems + _baseline.compare(violations, baseline, unit='lines')
    if not args.tighten and _baseline.self_tighten(args.baseline, errors, violations, baseline):
        return 1
    if args.tighten:
        changed = _baseline.tighten(args.baseline, violations, baseline)
        sys.stderr.write(f'tightened {changed} baseline line(s)\n')
        errors = [e for e in errors if 'new violation' in e or 'grew past' in e or 'missing' in e]
    if errors:
        sys.stderr.write(
            f'ERROR: README budget failed (root {ROOT_BUDGET} lines, others {OTHER_BUDGET}).\n'
            'Cut it to its purpose plus links to the docs site; never move the text into a comment.\n'
        )
        for e in errors:
            sys.stderr.write(f'  {e}\n')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
