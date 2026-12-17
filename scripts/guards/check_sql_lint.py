#!/usr/bin/env python3
"""Ratchet guard: SQLFluff findings in the tracked ``.sql`` files may not grow.

The tracked SQL (query-review files under ``scripts/perf/`` and a few one-off scripts) had no
linter. ``sqlfluff lint`` runs here with ``config/sqlfluff.cfg`` (``postgres`` dialect, the
``placeholder`` templater for bind placeholders: a file is never excluded to dodge a parse).
Findings are counted per ``path::RULE`` (a parse error is ``PRS``) and compared with
``baselines/sql_lint.txt``; the counts may only shrink. A missing ``sqlfluff``, a version other
than the pin, or output that is not JSON exits 2: never a silent pass.

Usage::

    check_sql_lint.py [--root DIR] [--baseline FILE]
    check_sql_lint.py --tighten
    check_sql_lint.py --write-baseline --reason TEXT [--force]
    check_sql_lint.py --empty
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _baseline as bl

_HERE = Path(__file__).resolve()
TOOL = 'sqlfluff'
#: The release backend/requirements-dev.txt pins; the guard refuses any other.
PINNED = '4.6.1'
CONFIG = 'scripts/guards/config/sqlfluff.cfg'
_VERSION = re.compile(r'version (?P<v>\d+\.\d+\.\d+)')


def tool_version(tool: str) -> str:
    """Return the version ``sqlfluff --version`` reports, or ''."""
    proc = subprocess.run(  # fixed argv  # nosec B603
        [tool, '--version'], capture_output=True, text=True, check=False
    )
    match = _VERSION.search(proc.stdout + proc.stderr)
    return match['v'] if match else ''


def parse(output: str) -> dict[str, int]:
    """Count ``path::RULE`` findings in ``sqlfluff lint --format json`` output."""
    try:
        files = json.loads(output)
    except json.JSONDecodeError as exc:
        msg = f'sqlfluff output is not JSON: {exc}'
        raise bl.ScanError(msg) from exc
    counts: Counter[str] = Counter()
    for entry in files:
        for violation in entry['violations']:
            counts[f'{entry["filepath"]}::{violation["code"]}'] += 1
    return dict(counts)


def scan(root: Path, tool: str = TOOL) -> dict[str, int]:
    """Lint every tracked SQL file and return the keyed finding counts."""
    if shutil.which(tool) is None:
        msg = f'{tool} is not on PATH (pip install sqlfluff=={PINNED}, or run the guard-sql-lint hook)'
        raise bl.ScanError(msg)
    found = tool_version(tool)
    if found != PINNED:
        msg = f'{tool} {PINNED} required, got {found!r}'
        raise bl.ScanError(msg)
    tracked = subprocess.run(  # fixed argv  # nosec B603 B607
        ['git', 'ls-files', '-z', '*.sql'], cwd=root, capture_output=True, text=True, check=True
    ).stdout.split('\0')
    files = [f for f in tracked if f and (root / f).is_file()]
    if not files:
        msg = f'no tracked SQL under {root}'
        raise bl.ScanError(msg)
    proc = subprocess.run(  # fixed argv  # nosec B603
        [
            tool,
            'lint',
            '--config',
            str(root / CONFIG),
            '--dialect',
            'postgres',
            '--format',
            'json',
            *files,
        ],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode not in (0, 1):
        msg = f'{tool} failed (exit {proc.returncode}): {proc.stderr.strip()[-400:]}'
        raise bl.ScanError(msg)
    return parse(proc.stdout)


def main(argv: list[str] | None = None) -> int:
    """Run the guard and return its exit code (0 clean, 1 findings, 2 unusable input)."""
    return bl.run_scan_guard(
        argv,
        doc=__doc__ or '',
        here=_HERE,
        marker=CONFIG,
        baseline_name='sql_lint.txt',
        scan=scan,
        unit='sqlfluff finding(s)',
        heading='sqlfluff findings beyond the baseline (fix the SQL, do not baseline):',
        ok_message=lambda f: f'sql: {sum(f.values())} findings, all in the baseline',
        catch=(subprocess.CalledProcessError,),
    )


if __name__ == '__main__':
    sys.exit(main())
