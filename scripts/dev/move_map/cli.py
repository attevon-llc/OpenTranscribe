"""The four modes of ``apply-move-map.py``; the usage text is the entry script's docstring."""

from __future__ import annotations

import argparse
import subprocess
from dataclasses import dataclass
from pathlib import Path

from move_map import globs, ledger, python_refs, rehearse, self_paths
from move_map.ledger import Row
from move_map.refs import ALIAS_CONFIGS, MIN_DOTTED_PARTS, Moves, dotted_names, read_aliases
from move_map.text import rewrite_text

#: Never rewritten and never checked: the plan, the move ledgers and the test-parity ledgers
#: name old paths on purpose, the changelog is history, the vendored legal documents are
#: byte-for-byte copies of the legal repo pinned by sha256 in their MANIFEST.json (a correction
#: goes to that repo, then a re-vendor), and the tool and its tests are full of example paths
#: (some of them real files) that must stay as written.
EXCLUDED = (
    'docs/design/repo-hardening/',
    'CHANGELOG.md',
    'backend/tests/parity/ledger/',
    'scripts/dev/apply-move-map.py',
    'scripts/dev/move_map/',
    'backend/tests/unit/tooling/test_apply_move_map',
    'backend/tests/unit/tooling/_move_map_tree.py',
    # Kernel sources are hash-pinned (`cargo xtask kernels check`): a comment edit changes the
    # hash. Their old script paths are updated at the next PTX rebuild.
    'engine/kernels/',
    # Vendored legal documents, held byte for byte to MANIFEST.json's sha256 (they change only
    # through a new vendored version, never by a path rewrite).
    'backend/app/legal/documents/',
    # The owner's Claude Code permission files: their allow/deny rules name script paths, and
    # only the owner edits them (ROOT-3's run rewrote .claude/settings.json).
    '.claude/settings.json',
    '.claude/settings.local.json',
)
EXIT_OK, EXIT_FOUND, EXIT_LEDGER = 0, 1, 2


@dataclass
class Tree:
    """A checkout and its ledger."""

    repo: Path
    rows: list[Row]

    def tracked(self) -> list[str]:
        """Every path in the index."""
        return ledger.tracked(self.repo)

    def read(self, path: str) -> str | None:
        """A tracked file's text; None for a binary file, a symlink or a missing file."""
        file = self.repo / path
        if file.is_symlink() or not file.is_file():
            return None
        try:
            return file.read_bytes().decode('utf-8')
        except UnicodeDecodeError:
            return None

    def aliases(self) -> dict[str, str] | None:
        """The frontend's import aliases, from the first config file that declares any."""
        for config in ALIAS_CONFIGS:
            found = read_aliases(self.read(config) or '')
            if found:
                return found
        return None

    def git(self, *arguments: str) -> None:
        """Run one git command in the checkout; a failure stops the tool."""
        subprocess.run(['git', *arguments], cwd=self.repo, check=True)


def split_by_state(rows: list[Row], files: set[str]) -> tuple[list[Row], list[Row], list[str]]:
    """Move rows as (not applied yet, applied, problems).

    Not applied: the old path is tracked and the new one is not. Applied: the reverse. Both or
    neither is a problem the tool will not guess its way out of.
    """
    pending, applied, problems = [], [], []
    for row in rows:
        if not row.moves:
            continue
        old_there, new_there = row.old in files, row.new in files
        if old_there and not new_there:
            pending.append(row)
        elif new_there and not old_there:
            applied.append(row)
        elif old_there:
            problems.append(f'{row.old}: both it and its new path {row.new} are tracked')
        else:
            problems.append(f'{row.old}: neither it nor its new path {row.new} is tracked')
    return pending, applied, problems


def destination_problems(tree: Tree, pending: list[Row]) -> list[str]:
    """Why a row's file cannot go to its new path, read from the disk before anything changes.

    ``split_by_state`` has already refused a new path that is tracked. Left to find: a file on
    disk there that git does not track (a byte-for-byte copy of the file to move is not in the
    way: ``git mv -f`` replaces it), and a folder of the new path that is a file.
    """
    problems = []
    for row in pending:
        old, new = tree.repo / row.old, tree.repo / row.new
        if (new.exists() or new.is_symlink()) and not _same_file(old, new):
            problems.append(
                f'{row.old}: its new path {row.new} is on disk and is not the same file'
            )
        problems += [
            f'{row.old}: {folder} of its new path {row.new} is a file'
            for folder in new.relative_to(tree.repo).parents
            if (tree.repo / folder).is_file()
        ]
    return problems


def _same_file(old: Path, new: Path) -> bool:
    plain = old.is_file() and new.is_file() and not old.is_symlink() and not new.is_symlink()
    return plain and old.read_bytes() == new.read_bytes()


def move_all(tree: Tree, pending: list[Row]) -> str | None:
    """``git mv`` every row, or none of them: the reason when a move failed and all were undone."""
    done: list[Row] = []
    for row in pending:
        (tree.repo / row.new).parent.mkdir(parents=True, exist_ok=True)
        try:
            tree.git('mv', '-f', '--', row.old, row.new)
        except subprocess.CalledProcessError as error:
            for moved in reversed(done):
                (tree.repo / moved.old).parent.mkdir(parents=True, exist_ok=True)
                tree.git('mv', '--', moved.new, moved.old)
            return f'git mv {row.old} {row.new} failed (exit {error.returncode})'
        done.append(row)
    return None


def rewritten(
    tree: Tree, moves: Moves, files: list[str]
) -> tuple[dict[str, str], list[str], list[str]]:
    """What a set of moves does to the tracked files.

    (new text of every file a move changes, the glob patterns that lose files, the references
    the tool saw and would not settle, as ``path:line: what it saw``).
    """
    changed: dict[str, str] = {}
    lost: list[str] = []
    review: list[str] = []
    if not moves.paths:
        return changed, lost, review
    for path in files:
        if path.startswith(EXCLUDED):
            continue
        text = tree.read(path)
        if text is None:
            continue
        new = text
        if path in moves.moving:
            new = self_paths.shift(new, path, moves.moving[path], moves.paths)
        from_tree = None
        if path.endswith('.py') and python_refs.needs_tree(new, path, moves):
            from_tree = python_refs.rewrite_python(new, path, moves)
        seen: list[str] = []
        new = rewrite_text(from_tree or new, path, moves, from_tree is not None, seen)
        if new != text:
            changed[path] = new
        lost += globs.losses(text, path, moves)
        review += [f'{moves.target(path)}:{line}' for line in seen]
    return changed, lost, review


def select(
    rows: list[Row], work_item: str | None, under: str | None, into: str | None = None
) -> list[Row]:
    """The rows of one work item (all when None), narrowed by an old and a new path prefix."""
    return [
        row
        for row in rows
        if (work_item is None or row.work_item == work_item)
        and (under is None or row.old.startswith(under))
        and (into is None or row.new.startswith(into))
    ]


def apply(
    tree: Tree, work_item: str, under: str | None, dry_run: bool, into: str | None = None
) -> int:
    """``--rows``: move what is not moved yet, then rewrite every reference to the rows' old paths.

    Rows that are already applied are not moved again, and references to their old paths are
    still rewritten: a second run, or a run after a merge brought in a new reference, finishes
    the job instead of failing.
    """
    files = tree.tracked()
    selected = select(tree.rows, work_item, under, into)
    pending, applied, problems = split_by_state(selected, set(files))
    problems += destination_problems(tree, pending)
    if problems:
        print('\n'.join(problems))
        return EXIT_LEDGER
    moving = {row.old: row.new for row in pending}
    paths = moving | {row.old: row.new for row in applied}
    changed, lost, review = rewritten(tree, Moves.of(paths, moving, files, tree.aliases()), files)
    # Move first, then write: a file is never left rewritten for a place it did not reach,
    # which a second run would shift again. A failed move undoes the ones before it.
    failure = None if dry_run else move_all(tree, pending)
    if failure is not None:
        print(f'STOPPED {failure}: every move of this run was undone, nothing was rewritten')
        return EXIT_LEDGER
    for row in pending:
        print(f'move {row.old} -> {row.new}')
    for path in sorted(changed):
        print(f'rewrite {path}')
        if not dry_run:
            (tree.repo / moving.get(path, path)).write_bytes(changed[path].encode('utf-8'))
    for line in lost:
        print(f'GLOB {line}')
    for line in review:
        print(f'REVIEW {line}')
    for row in selected:
        if row.action == 'DELETE' and row.old in files:
            print(f"NOT DELETED {row.old}: a DELETE row is the work item's to remove (git rm)")
    for old in sorted(paths):
        short = [name for name in dotted_names(old) if name.count('.') < MIN_DOTTED_PARTS - 1]
        if short:
            print(f'READ BY HAND {short[0]}: a two-part module name is rewritten in imports only')
    print(
        f'{work_item}: {len(pending)} moved, {len(applied)} already applied, '
        f'{len(changed)} files rewritten{" (dry run: nothing written)" if dry_run else ""}'
    )
    return EXIT_OK


def _lives_on(deleted: str, files: list[str]) -> bool:
    """True for a deleted root file whose bare name still names a tracked file in a folder."""
    return '/' not in deleted and any(path.endswith(f'/{deleted}') for path in files)


def check(tree: Tree) -> int:
    """``--check``: no tracked file still names the old path of an applied row.

    A row whose old path still exists is ignored: another lane applies it on its own branch.
    The same rewriters as ``--rows`` run without writing, so every form the tool can rewrite
    (the parent import form among them, read from the syntax tree) is a form it reports.
    """
    files = tree.tracked()
    _pending, applied, problems = split_by_state(tree.rows, set(files))
    paths = {row.old: row.new for row in applied}
    paths |= {
        row.old: f'<deleted>/{row.old}'
        for row in tree.rows
        if row.action == 'DELETE' and row.old not in files and not _lives_on(row.old, files)
    }
    changed, _lost, review = rewritten(tree, Moves.of(paths, {}, files, tree.aliases()), files)
    problems += review
    for path, new in sorted(changed.items()):
        old_lines, new_lines = (tree.read(path) or '').splitlines(), new.splitlines()
        if len(old_lines) != len(new_lines):
            problems.append(f'{path}: names an old path')
            continue
        for number, (before, after) in enumerate(zip(old_lines, new_lines, strict=True), start=1):
            if before != after:
                problems.append(f'{path}:{number}: {before.strip()}  ->  {after.strip()}')
    print(
        '\n'.join(problems) if problems else f'no leftover reference to {len(paths)} applied rows'
    )
    return EXIT_FOUND if problems else EXIT_OK


def coverage(tree: Tree, name: str) -> int:
    """``--coverage TREE``: every tracked path of the tree has exactly one row (L5 rule 2)."""
    problems = ledger.coverage_problems(tree.rows, tree.repo, name)
    print('\n'.join(problems) if problems else f'{name}: every tracked path has one row')
    return EXIT_FOUND if problems else EXIT_OK


def list_self_paths(tree: Tree, work_item: str | None, under: str | None) -> int:
    """``--self-paths``: lines of moving files that find files from the file's own location.

    Only rows whose folder changes. Exit 0 always: the list is for reading, not a gate.
    """
    files = set(tree.tracked())
    for row in select(tree.rows, work_item, under):
        if not row.moves or Path(row.old).parent == Path(row.new).parent:
            continue
        path = row.old if row.old in files else row.new
        print(
            '\n'.join(self_paths.listing(path, tree.read(path) or '')) or f'{path}: none',
            flush=True,
        )
    return EXIT_OK


def main(argv: list[str] | None, usage: str) -> int:
    """Parse the command line and run the one mode it names; the return value is the exit code."""
    parser = argparse.ArgumentParser(
        description=usage, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument('--rows', metavar='WORK_ITEM', help='apply the move rows of one work item')
    parser.add_argument(
        '--check', action='store_true', help='report leftover references to applied rows'
    )
    parser.add_argument(
        '--coverage', metavar='TREE', help='every tracked path under TREE has one row'
    )
    parser.add_argument(
        '--self-paths', action='store_true', help='list own-location lines of moving files'
    )
    parser.add_argument(
        '--rehearse',
        action='store_true',
        help='apply to a copy of HEAD, then prove --check is clean and a second run is empty',
    )
    parser.add_argument(
        '--under', metavar='PREFIX', help='with --rows: only rows whose OLD path starts so'
    )
    parser.add_argument(
        '--into', metavar='PREFIX', help='with --rows: only rows whose NEW path starts so'
    )
    parser.add_argument('--dry-run', action='store_true', help='with --rows: print, change nothing')
    parser.add_argument(
        '--repo', type=Path, default=Path.cwd(), help='checkout to work in (default: here)'
    )
    parser.add_argument(
        '--inventory', type=Path, help=f'ledger folder (default: REPO/{ledger.INVENTORY})'
    )
    options = parser.parse_args(argv)
    modes = [options.check, options.coverage is not None, options.self_paths, options.rehearse]
    if sum(modes) > 1 or (not any(modes) and options.rows is None):
        parser.error(
            'give exactly one of --rows, --check, --coverage, --self-paths, --rehearse '
            '(--self-paths and --rehearse may add --rows)'
        )
    try:
        rows = ledger.load(options.inventory or options.repo / ledger.INVENTORY)
    except ledger.LedgerError as error:
        print(error)
        return EXIT_LEDGER
    tree = Tree(options.repo, rows)
    if options.check:
        return check(tree)
    if options.coverage is not None:
        return coverage(tree, options.coverage)
    if options.self_paths:
        return list_self_paths(tree, options.rows, options.under)
    if options.rehearse:
        pending, _applied, _problems = split_by_state(rows, set(tree.tracked()))
        items = [options.rows] if options.rows else sorted({row.work_item for row in pending})
        return rehearse.run(
            options.repo, items, lambda copy, arguments: main(['--repo', str(copy), *arguments], '')
        )
    return apply(tree, options.rows, options.under, options.dry_run, options.into)
