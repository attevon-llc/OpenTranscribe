"""Command-line entry: scan a tree, apply the allowlist, report."""

from __future__ import annotations

import argparse
import ast
import json
import os
import sys
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from _audit_report import print_category_table

from audit_tests.allowlist import (
    ALLOWLIST_NAME,
    BACKLOG_PREFIX,
    AllowlistReasonError,
    apply_allowlist,
    load_allowlist,
)
from audit_tests.findings import CATEGORIES, Finding
from audit_tests.orphans import FileFacts, HelperStems, orphans_from_facts, summarise_source
from audit_tests.scan import scan_source
from audit_tests.selftest import run_selftest, selftest_main

_ORIG_WALK = ast.walk


def _memoized_walk(node: ast.AST) -> Iterator[ast.AST]:
    """``ast.walk`` with the result cached on the node (same nodes, same BFS order).

    Profiling (TEST_SPEED_PLAN appendix) put 80% of a whole-tree scan in the detectors each
    re-walking the same function subtree, some nested inside a walk. Trees live for one
    ``scan_file`` call and are never mutated, so the cache is dropped with the tree.
    """
    cached: tuple[ast.AST, ...] | None = node.__dict__.get('_ot_walk')
    if cached is None:
        cached = tuple(_ORIG_WALK(node))
        node.__dict__['_ot_walk'] = cached
    return iter(cached)


def install_memoized_walk() -> None:
    """Replace ``ast.walk`` with a memoized version so detectors share one traversal per node."""
    vars(ast)['walk'] = _memoized_walk


def _scan_one(job: tuple[Path, Path, HelperStems]) -> tuple[list[Finding], str, FileFacts]:
    """Parse one file once; return its detector findings and its orphan facts."""
    path, root, stems = job
    source = path.read_text(encoding='utf-8')
    rel = str(path.relative_to(root)) if path.is_relative_to(root) else str(path)
    try:
        tree: ast.Module | None = ast.parse(source)
    except SyntaxError:
        tree = None
    found = scan_source(source, rel, tree) if tree is not None else []
    key = path.relative_to(root).as_posix()
    return found, key, summarise_source(key, source, stems, tree)


def scan_tree_with_facts(
    paths: list[Path], root: Path
) -> tuple[list[Finding], dict[str, FileFacts]]:
    """Return the findings for ``paths`` in input order, and the orphan facts of every file.

    ``OT_AUDIT_WORKERS`` (default min(8, cpus)) caps the
    process pool (``concurrent.futures``); 1 scans serially. ``map`` preserves order, so the
    output is identical either way.
    """
    workers = int(os.environ.get('OT_AUDIT_WORKERS') or min(8, os.cpu_count() or 1))
    stems = HelperStems(p.relative_to(root).as_posix() for p in paths)
    jobs = [(p, root, stems) for p in paths]
    if workers <= 1 or len(jobs) < 2:
        results = [_scan_one(job) for job in jobs]
    else:
        with ProcessPoolExecutor(max_workers=workers, initializer=install_memoized_walk) as pool:
            results = list(pool.map(_scan_one, jobs, chunksize=16))
    return (
        [f for found, _, _ in results for f in found],
        {key: facts for _, key, facts in results},
    )


# ----------------------------------------------------------------------------------- main


def _build_parser(description: str) -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description=description, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument('root', type=Path, nargs='?', help='test tree to scan (e.g. backend/tests)')
    ap.add_argument('--category', choices=CATEGORIES, help='limit to one detector')
    ap.add_argument('--json', action='store_true', help='machine-readable output')
    ap.add_argument('--no-e2e', action='store_true', help='skip tests/e2e (scanned by default)')
    ap.add_argument('--list', action='store_true', help='print every finding, not just counts')
    ap.add_argument(
        '--selftest', action='store_true', help='audit the auditor against in-memory fixtures'
    )
    return ap


def _print_json(
    findings: list[Finding],
    unallowed: list[Finding],
    backlog: list[Finding],
    accepted: int,
    stale: list[str],
    selftest_failures: list[str],
) -> None:
    print(
        json.dumps(
            {
                'total': len(findings),
                'accepted': accepted,
                'backlog': len(backlog),
                'unallowlisted': len(unallowed),
                'stale_allowlist_entries': stale,
                'selftest_failures': selftest_failures,
                'by_category': dict(Counter(f.category for f in unallowed)),
                'backlog_by_category': dict(Counter(f.category for f in backlog)),
                'findings': [f.__dict__ for f in unallowed],
            },
            indent=2,
        )
    )


def _print_warnings(
    args: argparse.Namespace,
    unallowed: list[Finding],
    backlog: list[Finding],
    stale: list[str],
    selftest_failures: list[str],
) -> None:
    if selftest_failures:
        print(f'\n\033[31mSELF-TEST BROKEN — {len(selftest_failures)} detector(s) dead:\033[0m')
        for line in selftest_failures:
            print(f'  {line}')
        print('  The counts above are not trustworthy. Run --selftest.\n')
    if stale:
        print(f'\n\033[31m{len(stale)} allowlist key(s) hold more entries than findings:\033[0m')
        for key in stale[:20]:
            print(f'  {key}')
        if len(stale) > 20:
            print(f'  … {len(stale) - 20} more')
        print(f'  Delete the surplus lines from {args.root / ALLOWLIST_NAME}. One line buys')
        print('  one finding: a stale exemption is a blanket nobody reviews, and a surplus one')
        print('  keeps covering the assertions you did NOT fix.\n')
    if backlog:
        print(
            f'\033[1;33m{len(backlog)} finding(s) are DEFERRED WORK, not accepted patterns.\033[0m'
        )
        print(
            f'  They carry a `{BACKLOG_PREFIX}` reason in {args.root / ALLOWLIST_NAME}. '
            'This gate is green\n  because nothing NEW landed — not because the tree is clean.'
        )
    if unallowed:
        print(f'\n\033[31m{len(unallowed)} findings need a fix or an allowlist entry\033[0m')
        print(
            f'  allowlist: {args.root / ALLOWLIST_NAME}'
            '  (one "<file>::<test>::<category>  # reason" per line)\n'
        )


def main(description: str) -> int:
    """Run the test-quality audit over the given paths and return the exit code.

    Args:
        description: Text shown in ``--help``.
    """
    ap = _build_parser(description)
    args = ap.parse_args()

    install_memoized_walk()
    if args.selftest:
        return selftest_main()
    if args.root is None:
        ap.error('root is required unless --selftest is given')
    if not args.root.is_dir():
        print(f'error: {args.root} is not a directory', file=sys.stderr)
        return 2

    # A broken detector reports zero findings, so never let the tree scan speak without it.
    selftest_failures = run_selftest(verbose=False)

    paths = [
        path
        for path in sorted(args.root.rglob('*.py'))
        if not (args.no_e2e and 'e2e' in path.parts)
    ]
    findings, facts = scan_tree_with_facts(paths, args.root)
    findings += orphans_from_facts(facts)

    if args.category:
        findings = [f for f in findings if f.category == args.category]

    try:
        allowed = load_allowlist(args.root)
    except AllowlistReasonError as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    unallowed, backlog, accepted, all_stale = apply_allowlist(findings, allowed)

    # An allowlist entry with no finding left to cover is an entry nobody will ever delete.
    # Only meaningful on a FULL scan — a filtered one has not looked at the other categories.
    full_scan = not args.category and not args.no_e2e
    stale = all_stale if full_scan else []
    failed = bool(unallowed or stale or selftest_failures)

    if args.json:
        _print_json(findings, unallowed, backlog, accepted, stale, selftest_failures)
        return 1 if failed else 0

    print_category_table(
        args, findings, unallowed, backlog, accepted, CATEGORIES, 22, lambda f: f.test
    )
    _print_warnings(args, unallowed, backlog, stale, selftest_failures)
    if failed:
        return 1
    print('\n\033[32mno un-allowlisted findings\033[0m\n')
    return 0
