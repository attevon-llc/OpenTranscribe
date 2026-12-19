#!/usr/bin/env python3
"""Keep the hardening move ledgers true to the tracked tree (layout standard L5 rule 2).

Every tracked path of ``scripts``, ``backend/app``, ``frontend/src`` and ``backend/tests`` has one
row in ``docs/design/repo-hardening/inventory/move-map*.tsv``, and no unapplied row names a path
that is gone. A lane that adds or deletes a file without touching the ledger breaks that; the
suite found it a wave later. This script finds it at commit time and, with ``--write``, repairs it:

    backend/venv/bin/python scripts/guards/check_move_ledgers.py            # report, exit 1
    backend/venv/bin/python scripts/guards/check_move_ledgers.py --write    # repair
    backend/venv/bin/python scripts/guards/check_move_ledgers.py --staged   # the hook: act only
                                                                            # when a file was added,
                                                                            # deleted or renamed

``--write`` adds a ``keep`` row for a tracked path with no row, and turns a row whose path is gone
(old path and target both untracked) into a ``DELETE`` row. ``backend/tests`` rows are written by
``backend/tests/unit/tooling/_tests_move_rule.py --write`` (they depend on imports), which this
script only checks. Row parsing, ``git ls-files`` and the coverage rule are
``scripts/dev/move_map/ledger.py``, the code the move tool and its tests use.

Exit codes: 0 clean (or written), 1 findings.
"""

from __future__ import annotations

import argparse
import csv
import importlib
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / 'scripts' / 'dev'))
ledger = importlib.import_module('move_map.ledger')

#: Tree -> the ledger file that takes its new keep rows. ``backend/tests`` is the rule's.
WRITABLE = {
    'scripts': 'move-map.tsv',
    'backend/app': 'move-map.backend.tsv',
    'frontend/src': 'move-map.frontend.tsv',
}
TREES = (*WRITABLE, 'backend/tests')
TESTS_RULE = 'backend/venv/bin/python backend/tests/unit/tooling/_tests_move_rule.py --write'
SELF_WRITE = 'backend/venv/bin/python scripts/guards/check_move_ledgers.py --write'
KEEP_REASON = 'added after the move map was written (check_move_ledgers.py --write)'
DELETE_REASON = 'deleted after the move map was written (check_move_ledgers.py --write)'


def _row_cells(width: int, cells: list[str]) -> list[str]:
    """``cells`` (the eight columns) padded to the file's width with ``verified`` evidence."""
    return cells + ['-'] * (width - len(cells))


def _rewrite(path: Path, edit: dict[str, list[str]], add: list[list[str]]) -> None:
    """Replace rows by old path and place each ``add`` row before the first row sorting after it.

    The files are not wholly sorted (rows were appended in batches), so a re-sort would rewrite
    hundreds of unrelated lines; this way the diff is the new rows only.
    """
    with path.open(encoding='utf-8', newline='') as handle:
        lines = list(csv.reader(handle, delimiter='\t', quoting=csv.QUOTE_NONE))
    header, rows = lines[0], lines[1:]
    rows = [edit.get(row[0], row) for row in rows]
    for new in sorted(add):
        cells = _row_cells(len(header), new)
        at = next((i for i, row in enumerate(rows) if row[0] > cells[0]), len(rows))
        rows.insert(at, cells)
    text = ''.join('\t'.join(cells) + '\n' for cells in [header, *rows])
    path.write_text(text, encoding='utf-8')


def repair(inventory: Path, repo: Path) -> int:
    """Write the missing keep rows and the DELETE rows; return how many rows changed."""
    rows = ledger.load(inventory)
    added: dict[str, list[list[str]]] = {}
    edits: dict[str, dict[str, list[str]]] = {}
    for tree, name in WRITABLE.items():
        missing, stale = ledger.coverage_gaps(rows, repo, tree)
        added.setdefault(name, []).extend(
            [path, 'keep', 'keep', '-', '-', '-', 'keep', KEEP_REASON] for path in missing
        )
        for row in stale:
            edits.setdefault(row.source, {})[row.old] = [
                row.old,
                'DELETE',
                'DELETE',
                row.work_item,
                '-',
                '-',
                'applied',
                DELETE_REASON,
            ]
    changed = 0
    for name in sorted({*added, *edits}):
        add, edit = added.get(name, []), edits.get(name, {})
        if add or edit:
            _rewrite(inventory / name, _padded(edit, inventory / name), add)
            changed += len(add) + len(edit)
    return changed


def _padded(edit: dict[str, list[str]], path: Path) -> dict[str, list[str]]:
    with path.open(encoding='utf-8', newline='') as handle:
        width = len(next(csv.reader(handle, delimiter='\t', quoting=csv.QUOTE_NONE)))
    return {old: _row_cells(width, cells) for old, cells in edit.items()}


def problems(inventory: Path, repo: Path) -> list[str]:
    """Every coverage problem of the four trees, each with the command that repairs it."""
    rows = ledger.load(inventory)
    found = []
    for tree in TREES:
        fix = TESTS_RULE if tree == 'backend/tests' else SELF_WRITE
        found += [f'{line}  [fix: {fix}]' for line in ledger.coverage_problems(rows, repo, tree)]
    return found


def structure_changed(repo: Path) -> bool:
    """True when the index adds, deletes or renames a path under the four trees."""
    done = subprocess.run(
        ['git', 'diff', '--cached', '--name-status', '--no-renames'],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    for line in done.stdout.splitlines():
        status, _, path = line.partition('\t')
        if status in ('A', 'D') and any(path.startswith(f'{tree}/') for tree in TREES):
            return True
    return False


def main(argv: list[str] | None = None) -> int:
    """Parse the command line, run the check (or the repair), return the exit code."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--write', action='store_true', help='repair the ledgers')
    parser.add_argument(
        '--staged', action='store_true', help='hook mode: skip unless a path changed'
    )
    parser.add_argument('--repo', type=Path, default=REPO, help=argparse.SUPPRESS)
    options = parser.parse_args(argv)
    repo = options.repo
    inventory = repo / ledger.INVENTORY
    if options.staged and not structure_changed(repo):
        return 0
    if options.write:
        print(f'{repair(inventory, repo)} ledger rows written')
    found = problems(inventory, repo)
    if found:
        print('\n'.join(found))
        print(f'\n{len(found)} ledger problem(s). Repair, then `git add` the ledger files.')
    return 1 if found else 0


if __name__ == '__main__':
    sys.exit(main())
