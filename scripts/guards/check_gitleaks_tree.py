#!/usr/bin/env python3
"""Every tracked file passes gitleaks, not only the lines a commit happens to touch.

The commit-stage ``gitleaks`` hook scans the staged diff alone, so a finding on a line nobody
edits stays latent until the first commit that touches it (24 sat in the tree unlisted when this
guard landed). This guard writes the index (exactly what ``git ls-files`` lists) to a scratch
directory with ``git checkout-index`` and runs ``gitleaks dir`` over it. The scan picks up the
tracked ``.gitleaks.toml`` from that tree, so the rules and allowlists are the ones the commit
hook uses.

Secrets never leave gitleaks: it runs with ``--redact`` and this script prints only the file,
the line and the rule id of each finding.

The pre-commit hook runs this with the pinned gitleaks of the ``gitleaks`` hook environment on
``PATH`` (``.pre-commit-config.yaml``, push stage, alias ``gitleaks-tree``).

Usage::

    check_gitleaks_tree.py [--root DIR] [--gitleaks PATH]

Exit codes: 0 clean, 1 a finding, 2 the scan could not run.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def export_index(root: Path, dest: Path) -> None:
    """Write every tracked file of ``root``'s index under ``dest``."""
    subprocess.run(
        ['git', '-C', str(root), 'checkout-index', '--all', f'--prefix={dest}/'],
        check=True,
    )


def scan(gitleaks: str, tree: Path, report: Path) -> None:
    """Run gitleaks over ``tree`` and write its redacted JSON report to ``report``."""
    subprocess.run(
        [
            gitleaks,
            'dir',
            '--redact',
            '--no-banner',
            '--log-level',
            'error',
            '--exit-code',
            '0',
            '--report-format',
            'json',
            '--report-path',
            str(report),
            '.',
        ],
        cwd=tree,
        check=True,
    )


def findings(report: Path) -> list[str]:
    """One ``file:line rule`` line per finding in a gitleaks JSON report, sorted."""
    rows = json.loads(report.read_text(encoding='utf-8') or '[]')
    return sorted(f'{row["File"]}:{row["StartLine"]} {row["RuleID"]}' for row in rows)


def main(argv: list[str] | None = None) -> int:
    """Scan the index and print each finding; return the exit code."""
    parser = argparse.ArgumentParser(description='Run gitleaks over every tracked file.')
    parser.add_argument('--root', type=Path, default=REPO_ROOT, help='repository to scan')
    parser.add_argument('--gitleaks', default='gitleaks', help='gitleaks binary (default: PATH)')
    args = parser.parse_args(argv)

    binary = shutil.which(args.gitleaks)
    if binary is None:
        print(f'check_gitleaks_tree: {args.gitleaks!r} not found on PATH', file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory(prefix='gitleaks-tree-') as scratch:
        tree, report = Path(scratch) / 'tree', Path(scratch) / 'report.json'
        try:
            export_index(args.root, tree)
            scan(binary, tree, report)
        except subprocess.CalledProcessError as exc:
            print(f'check_gitleaks_tree: {exc}', file=sys.stderr)
            return 2
        found = findings(report)
    for line in found:
        print(line)
    if found:
        print(
            f'{len(found)} gitleaks finding(s) in tracked files. Remove a real secret and rotate'
            ' it; a fixture or documented example gets a scoped [[allowlists]] entry with a'
            ' description in .gitleaks.toml.',
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
