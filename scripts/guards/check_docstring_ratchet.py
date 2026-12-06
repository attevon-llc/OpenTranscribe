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

import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _baseline as bl
import check_ruff_ratchet as ruff_guard

_HERE = Path(__file__).resolve()
CONVENTION = 'lint.pydocstyle.convention="google"'
# Generated from engine/proto (pyproject.toml's extend-exclude, which --isolated cannot read): the
# gRPC stubs copy each proto comment into a docstring in a layout that breaks D200, D205 and D415
# whatever the comment says.
GENERATED = 'backend/app/engine_client/_gen'


def docstring_findings(root: Path) -> dict[str, int]:
    """Count ``D`` findings per ``path::CODE`` over the ratchet targets."""
    rows = ruff_guard.run_ruff(
        root, '--select', 'D', '--config', CONVENTION, '--extend-exclude', GENERATED
    )
    counts: Counter[str] = Counter()
    for row in rows:
        counts[f'{ruff_guard._rel(root, row["filename"])}::{row["code"]}'] += 1
    return dict(counts)


def docstring_scan(root: Path) -> dict[str, int]:
    """Check the pinned ruff, then count the findings."""
    ruff_guard.check_ruff_version(root)
    return docstring_findings(root)


def main(argv: list[str] | None = None) -> int:
    """Run the guard and return its exit code (0 clean, 1 findings, 2 unusable input)."""
    return bl.run_scan_guard(
        argv,
        doc=__doc__ or '',
        here=_HERE,
        marker='backend/app',
        baseline_name='docstrings.txt',
        scan=docstring_scan,
        unit='docstring finding(s)',
        heading='pydocstyle findings beyond the baseline (write the docstring, do not baseline):',
        ok_message=lambda f: (
            f'docstrings: {sum(f.values())} findings in {len(f)} file/rule pairs, within the baseline'
        ),
    )


if __name__ == '__main__':
    sys.exit(main())
