"""The move ledger: every ``inventory/move-map*.tsv`` read as one table (layout standard L5).

One header for every file, so a new ledger (``move-map.docs.tsv``, ``move-map.tests.tsv``) is
read by the same code: the first eight columns are ``HEADER``, and a file may add the one
evidence column ``verified`` after them. Anything else is refused.
"""

from __future__ import annotations

import csv
import subprocess
from dataclasses import dataclass
from pathlib import Path

INVENTORY = 'docs/design/repo-hardening/inventory'
HEADER = (
    'old_path',
    'new_path',
    'action',
    'work_item',
    'contract_row',
    'self_paths',
    'status',
    'reason',
)
OPTIONAL_COLUMN = 'verified'
ACTIONS = ('keep', 'move', 'DELETE')


class LedgerError(Exception):
    """The ledger files break a rule; the message lists every problem."""


@dataclass(frozen=True)
class Row:
    """One ledger row. ``new`` is a path for a move, else the action word."""

    old: str
    new: str
    action: str
    work_item: str
    self_paths: str
    source: str

    @property
    def moves(self) -> bool:
        """True for a row that moves a file (not ``keep``, not ``DELETE``)."""
        return self.action == 'move'


def header_problems(name: str, header: list[str]) -> list[str]:
    """Why a ledger file's header line is not the one header (empty when it is)."""
    columns = tuple(header)
    if columns in (HEADER, (*HEADER, OPTIONAL_COLUMN)):
        return []
    wanted = '\t'.join(HEADER)
    return [f'{name}: header must be "{wanted}" (then, optionally, "{OPTIONAL_COLUMN}")']


def _read_file(path: Path) -> tuple[list[Row], list[str]]:
    with path.open(encoding='utf-8', newline='') as handle:
        lines = list(csv.reader(handle, delimiter='\t', quoting=csv.QUOTE_NONE))
    if not lines:
        return [], [f'{path.name}: empty file']
    problems = header_problems(path.name, lines[0])
    if problems:
        return [], problems
    rows = []
    for number, cells in enumerate(lines[1:], start=2):
        where = f'{path.name}:{number}'
        if len(cells) != len(lines[0]):
            problems.append(f'{where}: {len(cells)} columns, the header has {len(lines[0])}')
            continue
        old, new, action, work_item, _contract, self_paths = cells[:6]
        if action not in ACTIONS:
            problems.append(f'{where}: action {action!r} is not one of {", ".join(ACTIONS)}')
        elif action != 'move' and new != action:
            problems.append(f'{where}: a {action} row writes {action!r} as its new path')
        elif action == 'move' and (new in ACTIONS or new == old):
            problems.append(f'{where}: a move row needs a new path that differs from the old')
        rows.append(Row(old, new, action, work_item, self_paths, path.name))
    return rows, problems


def load(inventory: Path) -> list[Row]:
    """Every row of every ledger file, after the rules that hold across all of them.

    Raises:
        LedgerError: a bad header or row, a path twice as ``old``, two rows with one target, or
            a ``new`` path that is another row's ``old`` (a chain the tool would apply in an
            order nobody chose).
    """
    rows: list[Row] = []
    problems: list[str] = []
    files = sorted(inventory.glob('move-map*.tsv'))
    if not files:
        raise LedgerError(f'no move-map*.tsv under {inventory}')
    for path in files:
        found, bad = _read_file(path)
        rows += found
        problems += bad
    first_by_old: dict[str, Row] = {}
    for row in rows:
        if row.old in first_by_old:
            other = first_by_old[row.old].source
            problems.append(f'{row.old}: twice as old_path ({other}, {row.source})')
        first_by_old.setdefault(row.old, row)
    target_of: dict[str, Row] = {}
    for row in rows:
        if not row.moves:
            continue
        if row.new in first_by_old:
            problems.append(f'{row.old}: new_path {row.new} is the old_path of another row')
        if row.new in target_of:
            problems.append(f'{row.new}: the target of both {target_of[row.new].old} and {row.old}')
        target_of.setdefault(row.new, row)
    if problems:
        raise LedgerError('\n'.join(problems))
    return rows


def tracked(repo: Path, tree: str = '.') -> list[str]:
    """``git ls-files`` under ``tree``: what the index holds, so a fresh ``git mv`` counts."""
    done = subprocess.run(
        ['git', 'ls-files', '-z', '--', tree], cwd=repo, capture_output=True, text=True, check=True
    )
    return sorted(path for path in done.stdout.split('\0') if path)


def coverage_gaps(rows: list[Row], repo: Path, tree: str) -> tuple[list[str], list[Row]]:
    """Tracked paths of one tree with no row, and rows of the tree whose path is gone for no reason.

    A tracked path is covered by a row that names it as ``old`` (not applied yet) or as ``new``
    (applied). ``load`` has already refused a path that two rows name. A row is gone on purpose
    when it is a ``DELETE`` or a ``move`` whose target is tracked.
    """
    prefix = tree.rstrip('/') + '/'
    everything = set(tracked(repo))
    paths = {path for path in everything if path.startswith(prefix)}
    by_old = {row.old for row in rows}
    by_new = {row.new for row in rows if row.moves}
    missing = sorted(paths - by_old - by_new)
    stale = [
        row
        for row in rows
        if row.old.startswith(prefix)
        and row.old not in paths
        and not (row.action == 'DELETE' or (row.moves and row.new in everything))
    ]
    return missing, stale


def coverage_problems(rows: list[Row], repo: Path, tree: str) -> list[str]:
    """L5 rule 2 for one tree: every tracked path has a row, and every unapplied row a file."""
    missing, stale = coverage_gaps(rows, repo, tree)
    return [f'{path}: tracked, no ledger row' for path in missing] + [
        f'{row.old}: a {row.action} row ({row.source}) for a path that is not tracked'
        for row in stale
    ]
