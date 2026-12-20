#!/usr/bin/env python3
"""A deleted or renamed test needs a row in the parity ledger.

Compares the test ids of every changed test file at ``--base`` with the same files at the head and
fails for an id that is gone and has no ledger row. Test ids: Python ``path::Class.test_name``,
Rust ``path::fn_name`` after ``#[test]``, TypeScript and JavaScript ``path::title`` of ``it(`` and
``test(``.

Ledger: ``backend/tests/parity/ledger/*.tsv``, one row per line,
``<test id><TAB><replacement id or reason>``; ``#`` lines are comments. One file per work item
(``be-7.tsv``). The ledger is read at the head, so the commit that deletes a test carries its row.

Modes: default is the staged change against HEAD (the commit hook). At a phase exit use
``--base <the phase's base commit> --head HEAD``. In CI the index equals HEAD, so the default mode
has nothing to compare; there use ``--merge-base --base <target branch> --head HEAD``, which
compares the point where the PR left the target (``git merge-base``) with the head, so tests the
target gained meanwhile are not read as deletions. Exits 0 at once when no test file changed.
Exit codes: 0 clean, 1 a test has no row, 2 unusable input (git failed, no ledger folder).
"""

from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _baseline as bl

_HERE = Path(__file__).resolve().parent
LEDGER_DIR = 'backend/tests/parity/ledger'
TEST_PATH = re.compile(
    r'(^|/)(tests?|__tests__|e2e|spec)/|(^|/)test_[^/]*$|_test\.[a-z]+$|\.(test|spec)\.[a-z]+$'
)
#: Sources that hold test ids; an image or fixture under a tests folder is never read as text.
TEST_SOURCE = re.compile(r'\.(py|rs|tsx?|jsx?|mjs)$')
RUST_TEST = re.compile(r'#\[(?:tokio::)?test[^\]]*\]\s*(?:#\[[^\]]*\]\s*)*(?:async\s+)?fn\s+(\w+)')
JS_TEST = re.compile(r"""\b(?:it|test)\(\s*(['"`])(.+?)\1""")


def git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run ``git -C root args``; the caller reads the return code."""
    return subprocess.run(
        ['git', '-C', str(root), *args], capture_output=True, text=True, check=False
    )


def blob(root: Path, ref: str | None, rel: str) -> str | None:
    """File text at ``ref`` (None means the index); None when the file is absent there."""
    out = git(root, 'show', f'{ref}:{rel}' if ref else f':{rel}')
    return out.stdout if out.returncode == 0 else None


def python_ids(rel: str, text: str) -> set[str]:
    """Ids ``path::Class.test_name`` of every ``test*`` function in a Python source."""
    ids: set[str] = set()

    def walk(body: list[ast.stmt], prefix: str) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                walk(node.body, f'{prefix}{node.name}.')
            elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith(
                'test'
            ):
                ids.add(f'{rel}::{prefix}{node.name}')

    walk(ast.parse(text).body, '')
    return ids


def test_ids(rel: str, text: str) -> set[str]:
    """Test ids of ``text`` by language (Python, Rust, TypeScript/JavaScript)."""
    if rel.endswith('.py'):
        return python_ids(rel, text)
    if rel.endswith('.rs'):
        return {f'{rel}::{m}' for m in RUST_TEST.findall(text)}
    if re.search(r'\.(ts|tsx|js|jsx|mjs)$', rel):
        return {f'{rel}::{m[1]}' for m in JS_TEST.findall(text)}
    return set()


def ledger_ids(root: Path, head: str | None) -> tuple[set[str], list[str]]:
    """Ids with a row at ``head`` (None: the index), and the malformed rows found."""
    listing = (
        git(root, 'ls-tree', '-r', '--name-only', head, '--', LEDGER_DIR)
        if head
        else git(root, 'ls-files', '--', LEDGER_DIR)
    )
    ids: set[str] = set()
    bad: list[str] = []
    for rel in listing.stdout.splitlines():
        if not rel.endswith('.tsv'):
            continue
        for lineno, line in enumerate((blob(root, head, rel) or '').splitlines(), start=1):
            if not line.strip() or line.startswith('#'):
                continue
            parts = line.split('\t')
            if len(parts) < 2 or not parts[0].strip() or not parts[1].strip():
                bad.append(f'{rel}:{lineno}: expected "<old id><TAB><replacement id or reason>"')
                continue
            ids.add(parts[0])
    return ids, bad


def merge_base(root: Path, ref: str, head: str | None) -> tuple[str | None, str]:
    """``git merge-base ref head`` (head None: HEAD) as ``(commit, error text)``."""
    out = git(root, 'merge-base', ref, head or 'HEAD')
    commit = out.stdout.strip()
    return (commit, '') if out.returncode == 0 and commit else (None, out.stderr.strip())


def check(root: Path, base: str, head: str | None) -> tuple[int, list[str]]:
    """Return ``(exit code, messages)`` for the change from ``base`` to ``head`` (None: index)."""
    diff = git(
        root, 'diff', '--no-renames', '--name-only', base, *([head] if head else ['--cached'])
    )
    if diff.returncode != 0:
        return 2, [f'git diff failed: {diff.stderr.strip()}']
    changed = [f for f in diff.stdout.splitlines() if TEST_PATH.search(f) and TEST_SOURCE.search(f)]
    if not changed:
        return 0, []
    ledger, bad = ledger_ids(root, head)
    errors = list(bad)
    for rel in changed:
        old = blob(root, base, rel)
        if old is None:
            continue
        new = blob(root, head, rel)
        try:
            gone = test_ids(rel, old) - (test_ids(rel, new) if new is not None else set())
        except SyntaxError:
            errors.append(f'{rel}: does not parse at the head or base (fails closed)')
            continue
        errors += [
            f'{tid}: test removed or renamed with no row in {LEDGER_DIR}/*.tsv'
            for tid in sorted(gone)
            if tid not in ledger
        ]
    return (1 if errors else 0), errors


def main(argv: list[str] | None = None) -> int:
    """Command-line entry; returns the process exit code."""
    parser = argparse.ArgumentParser(description=(__doc__ or '').strip().splitlines()[0])
    parser.add_argument('--root', type=Path, default=None, help='repository root (default: found)')
    parser.add_argument('--base', default='HEAD')
    parser.add_argument('--head', default=None, help='a ref; default is the index (staged change)')
    parser.add_argument(
        '--merge-base',
        action='store_true',
        help='compare the merge-base of --base and the head with the head (the CI mode)',
    )
    args = parser.parse_args(argv)
    try:
        root = args.root or bl.find_root(_HERE, ('scripts/guards/_baseline.py',))
    except bl.ScanError as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    base = args.base
    if args.merge_base:
        base, why = merge_base(root, args.base, args.head)
        if base is None:
            print(f'error: git merge-base failed: {why}', file=sys.stderr)
            return 2
    code, messages = check(root, base, args.head)
    if code == 2:
        print('error: ' + '; '.join(messages), file=sys.stderr)
    elif messages:
        print('ERROR: a deleted or renamed test needs a parity ledger row', file=sys.stderr)
        for line in messages:
            print(f'  {line}', file=sys.stderr)
    return code


if __name__ == '__main__':
    sys.exit(main())
