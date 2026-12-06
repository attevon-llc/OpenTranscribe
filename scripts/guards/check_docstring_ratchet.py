#!/usr/bin/env python3
"""Ratchet guard: pydocstyle (``D``) findings per file and rule may not grow.

The repo's Python standard is Google-style docstrings (root CLAUDE.md, ``~/.claude/rules/python.md``;
``[tool.ruff.lint.pydocstyle] convention = "google"`` in backend/pyproject.toml), but the ruff ``D``
rules were never selected, so nothing checked it: a public function with no docstring, a summary
that does not end in a period or a missing ``Args:`` entry all passed. Enabling the rules outright
fails on thousands of existing docstrings, so they are counted here: ``ruff check --select D`` with
the Google convention, over the same targets as ``check_ruff_ratchet.py`` (``backend/app``,
``backend/scripts``, ``scripts``, ``backend/alembic``; tests are excluded), counted per
``path::CODE``. The counts are compared with ``baselines/docstrings.txt`` and may only shrink.
New code is therefore held to the full rule set. ``noqa`` comments and per-file ignores cannot hide
a finding (``--isolated --ignore-noqa``, like the other ruff ratchets).

Fixing: ``ruff check --isolated --select D --config 'lint.pydocstyle.convention="google"' <path>``
lists the findings of a file; D212, D209, D202, D403 and D416 have a ruff auto-fix (``--fix``), the
rest need a written docstring. After a fix, ``--tighten`` lowers the baseline.

Usage::

    check_docstring_ratchet.py [--root DIR] [--baseline FILE]
    check_docstring_ratchet.py --tighten
    check_docstring_ratchet.py --write-baseline --reason TEXT [--force]
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _baseline as bl
import check_ruff_ratchet as ruff_guard

_HERE = Path(__file__).resolve()
CONVENTION = 'lint.pydocstyle.convention="google"'


def docstring_findings(root: Path) -> dict[str, int]:
    """Count ``D`` findings per ``path::CODE`` over the ratchet targets."""
    rows = ruff_guard.run_ruff(root, '--select', 'D', '--config', CONVENTION)
    counts: Counter[str] = Counter()
    for row in rows:
        counts[f'{ruff_guard._rel(root, row["filename"])}::{row["code"]}'] += 1
    return dict(counts)


def main(argv: list[str] | None = None) -> int:
    """Run the guard and return its exit code (0 clean, 1 findings, 2 unusable input)."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--root', type=Path, default=None, help='repository root (default: found)')
    parser.add_argument('--baseline', type=Path, default=None, help='baseline file')
    parser.add_argument('--tighten', action='store_true', help='lower values / drop stale entries')
    bl.add_baseline_args(parser)
    args = parser.parse_args(argv)
    try:
        root = args.root or bl.find_root(_HERE, ('backend/app',))
        baseline_path = args.baseline or (root / 'scripts/guards/baselines/docstrings.txt')
        ruff_guard.check_ruff_version(root)
        findings = docstring_findings(root)
        if args.write_baseline:
            written: int = bl.run_write_baseline(args, baseline_path, findings)
            return written
        baseline = bl.load(baseline_path)
    except (bl.ScanError, ValueError, OSError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    return bl.finish_ratchet(
        args,
        baseline_path,
        findings,
        baseline,
        unit='docstring finding(s)',
        heading='pydocstyle findings beyond the baseline (write the docstring, do not baseline):',
        ok_message=f'docstrings: {sum(findings.values())} findings in {len(findings)} file/rule pairs, within the baseline',
    )


if __name__ == '__main__':
    sys.exit(main())
