#!/usr/bin/env python3
"""Ratchet guard: shell dead code (ShellCheck SC2329, SC2317) may not grow.

SC2329 ("this function is never invoked") and SC2317 ("command appears to be unreachable") are
``info`` findings, so the ``shellcheck`` pre-commit hook (``--severity=warning``) never reports
them and ShellCheck has no baseline of its own. This guard runs
``shellcheck --severity=info --include=SC2329,SC2317 --format=json1`` over the tracked shell files
and counts findings per ``path::SCnnnn`` against ``baselines/shell_dead_code.txt``; the counts may
only shrink. A missing ``shellcheck``, a version other than the pin (SC2329 needs 0.11 or later),
or output that is not JSON exits 2: never a silent pass.

Usage::

    check_shell_dead_code.py [--root DIR] [--baseline FILE]
    check_shell_dead_code.py --tighten
    check_shell_dead_code.py --write-baseline --reason TEXT [--force]
    check_shell_dead_code.py --empty
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _baseline as bl

_HERE = Path(__file__).resolve()
TOOL = 'shellcheck'
#: The ShellCheck release of the pinned ``shellcheck-py`` wheel (0.12.0.1); any other is refused.
PINNED = '0.12.0'
MARKER = 'scripts/guards/check_shell_dead_code.py'
_VERSION = re.compile(r'^version: (?P<v>\d+\.\d+\.\d+)', re.MULTILINE)


def tool_version(tool: str) -> str:
    """Return the version ``shellcheck --version`` reports, or ''."""
    proc = subprocess.run(  # fixed argv
        [tool, '--version'], capture_output=True, text=True, check=False
    )
    match = _VERSION.search(proc.stdout)
    return match['v'] if match else ''


def parse(output: str) -> dict[str, int]:
    """Count ``path::SCnnnn`` findings in ``--format=json1`` output."""
    try:
        comments = json.loads(output)['comments']
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        msg = f'shellcheck output is not json1: {exc}'
        raise bl.ScanError(msg) from exc
    counts: Counter[str] = Counter()
    for comment in comments:
        counts[f'{comment["file"]}::SC{comment["code"]}'] += 1
    return dict(counts)


def scan(root: Path, tool: str = TOOL, jobs: int | None = None) -> dict[str, int]:
    """Check every tracked shell file in ``jobs`` parallel batches; return keyed finding counts."""
    if shutil.which(tool) is None:
        msg = f'{tool} is not on PATH (pip install shellcheck-py==0.12.0.1, or run the hook)'
        raise bl.ScanError(msg)
    found = tool_version(tool)
    if found != PINNED:
        msg = f'{tool} {PINNED} required, got {found!r}'
        raise bl.ScanError(msg)
    tracked = subprocess.run(  # fixed argv
        ['git', 'ls-files', '-z', '*.sh', '*.bash'],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split('\0')
    files = [f for f in tracked if f and (root / f).is_file()]
    if not files:
        msg = f'no tracked shell files under {root}'
        raise bl.ScanError(msg)
    jobs = max(1, min(len(files), jobs if jobs is not None else (os.cpu_count() or 1)))
    # ShellCheck checks each file on its own (no ``-x``, so no ``source`` following) and one
    # process runs them serially: about 85 s over the tree against about 4 s split into one
    # batch per core. Largest files first, dealt round-robin, so no batch holds two big ones.
    ordered = sorted(files, key=lambda f: (root / f).stat().st_size, reverse=True)
    batches = [ordered[i::jobs] for i in range(jobs)]
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        outputs = list(pool.map(lambda batch: _check(root, tool, batch), batches))
    total: Counter[str] = Counter()
    for output in outputs:
        total.update(parse(output))
    return dict(total)


def _check(root: Path, tool: str, files: list[str]) -> str:
    """Run one ShellCheck process over ``files`` and return its json1 output."""
    proc = subprocess.run(  # fixed argv
        [tool, '--severity=info', '--include=SC2329,SC2317', '--format=json1', '--norc', *files],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode not in (0, 1):
        msg = f'{tool} failed (exit {proc.returncode}): {proc.stderr.strip()[-400:]}'
        raise bl.ScanError(msg)
    return proc.stdout


def main(argv: list[str] | None = None) -> int:
    """Run the guard and return its exit code (0 clean, 1 findings, 2 unusable input)."""
    return bl.run_scan_guard(
        argv,
        doc=__doc__ or '',
        here=_HERE,
        marker=MARKER,
        baseline_name='shell_dead_code.txt',
        scan=scan,
        unit='shell dead-code finding(s)',
        heading='shell dead code beyond the baseline (delete it, do not baseline):',
        ok_message=lambda f: f'shell: {sum(f.values())} dead-code findings, all in the baseline',
        catch=(subprocess.CalledProcessError,),
    )


if __name__ == '__main__':
    sys.exit(main())
