#!/usr/bin/env python3
"""Ratchet guard: markdownlint findings in the tracked Markdown may not grow.

Markdown is the one source language that had no check at all (578 tracked files: the published
docs site, design plans, per-package CLAUDE.md files). ``markdownlint-cli2`` (the pinned release the
``guard-markdown`` hook installs) runs here with a narrow rule set, ``.markdownlint-cli2.jsonc``,
that holds only rules whose violation is a rendering or navigation defect: unlabelled code fences
(``MD040``), several H1s in one file (``MD025``), a heading with no space after ``#`` (``MD018``),
spaces inside emphasis or code spans (``MD037``, ``MD038``), table rows with the wrong pipe or
column count (``MD055``, ``MD056``), links to a heading that does not exist (``MD051``) and empty
or undefined links (``MD042``, ``MD052``). Blank-line and line-length style is deliberately left
out: it is 5,000 findings of taste, not defects.

Findings are counted per ``path::RULE`` and compared with ``baselines/markdown_lint.txt``; the
counts may only shrink. Files the repo does not own (vendored sources, verbatim upstream copies) are
excluded in the config. A missing ``markdownlint-cli2``, a version other than the pin, or output
that is not a finding exits 2: never a silent pass.

Usage::

    check_markdown_lint.py [--root DIR] [--baseline FILE]
    check_markdown_lint.py --tighten
    check_markdown_lint.py --write-baseline --reason TEXT [--force]
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _baseline as bl

_HERE = Path(__file__).resolve()
TOOL = 'markdownlint-cli2'
#: The release the hook installs; the guard refuses any other so a newer rule set cannot move counts.
PINNED = '0.24.2'
_FINDING = re.compile(r'^(?P<path>[^:\n]+\.md):\d+(?::\d+)? (?:error|warning) (?P<rule>MD\d+)/')
_VERSION = re.compile(r'markdownlint-cli2 v(?P<v>\d+\.\d+\.\d+)')


def tool_version(tool: str) -> str:
    """Return the version ``markdownlint-cli2`` reports (its first output line), or ''."""
    proc = subprocess.run(  # fixed argv  # nosec B603
        [tool, '--help'], capture_output=True, text=True, check=False
    )
    match = _VERSION.search(proc.stdout + proc.stderr)
    return match['v'] if match else ''


def parse(output: str) -> dict[str, int]:
    """Count ``path::RULE`` findings in markdownlint-cli2's default text output."""
    counts: Counter[str] = Counter()
    for line in output.splitlines():
        match = _FINDING.match(line)
        if match:
            counts[f'{match["path"]}::{match["rule"]}'] += 1
    return dict(counts)


def scan(root: Path, tool: str = TOOL) -> dict[str, int]:
    """Lint every tracked Markdown file and return the keyed finding counts."""
    if shutil.which(tool) is None:
        msg = f'{tool} is not on PATH (the guard-markdown pre-commit hook installs {PINNED})'
        raise bl.ScanError(msg)
    found = tool_version(tool)
    if found != PINNED:
        msg = f'{tool} {PINNED} required, got {found!r}'
        raise bl.ScanError(msg)
    tracked = subprocess.run(  # fixed argv  # nosec B603 B607
        ['git', 'ls-files', '-z', '*.md'], cwd=root, capture_output=True, text=True, check=True
    ).stdout.split('\0')
    files = [f for f in tracked if f]
    if not files:
        msg = f'no tracked Markdown under {root}'
        raise bl.ScanError(msg)
    proc = subprocess.run(  # fixed argv  # nosec B603
        [tool, '--no-globs', *files], cwd=root, capture_output=True, text=True, check=False
    )
    if proc.returncode not in (0, 1):
        msg = (
            f'{tool} failed (exit {proc.returncode}): {(proc.stderr or proc.stdout).strip()[-400:]}'
        )
        raise bl.ScanError(msg)
    findings = parse(proc.stdout + proc.stderr)
    if proc.returncode == 1 and not findings:
        msg = f'{tool} reported failure but no finding was readable: {proc.stderr.strip()[-400:]}'
        raise bl.ScanError(msg)
    return findings


def main(argv: list[str] | None = None) -> int:
    """Run the guard and return its exit code (0 clean, 1 findings, 2 unusable input)."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--root', type=Path, default=None, help='repository root (default: found)')
    parser.add_argument('--baseline', type=Path, default=None, help='baseline file')
    parser.add_argument('--tighten', action='store_true', help='lower values / drop stale entries')
    bl.add_baseline_args(parser)
    args = parser.parse_args(argv)
    try:
        root = args.root or bl.find_root(_HERE, ('.markdownlint-cli2.jsonc',))
        baseline_path = args.baseline or (root / 'scripts/guards/baselines/markdown_lint.txt')
        findings = scan(root)
        if args.write_baseline:
            written: int = bl.run_write_baseline(args, baseline_path, findings)
            return written
        baseline = bl.load(baseline_path)
    except (bl.ScanError, ValueError, subprocess.CalledProcessError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    return bl.finish_ratchet(
        args,
        baseline_path,
        findings,
        baseline,
        unit='markdown finding(s)',
        heading='markdownlint findings beyond the baseline (fix the Markdown, do not baseline):',
        ok_message=f'markdown: {sum(findings.values())} findings, all in the baseline',
    )


if __name__ == '__main__':
    sys.exit(main())
