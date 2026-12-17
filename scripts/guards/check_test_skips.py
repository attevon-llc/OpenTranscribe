#!/usr/bin/env python3
"""Ratchet guard: skipped, ignored and expected-fail tests only fall in number.

Counted per test file (value: skip sites in the file) and recorded in
``scripts/guards/baselines/test_skips.txt``; the baseline can only shrink. A skip that fires on
every host is a deleted test, and a bug you cannot fix now is a tracked issue, not a silent skip.

Skip sites counted, by language:

* Python: ``pytest.skip(``, ``pytest.xfail(``, ``pytest.importorskip(``, ``mark.skip``,
  ``mark.skipif``, ``mark.xfail``, ``unittest.skip*``, ``expectedFailure``, ``skipTest(``.
* Rust: ``#[ignore]``.
* TypeScript and JavaScript (vitest): ``.skip(``, ``.skipIf(``, ``.todo(``, ``xit(``, ``xdescribe(``.

Unconditional skips and ``xfail`` end at zero; a conditional skip stays only while its baseline
reason says why. A test file is any tracked file under a ``tests``, ``__tests__``, ``e2e`` or
``spec`` directory, a ``test_*`` / ``*_test.*`` file, or a ``*.test.*`` / ``*.spec.*`` file.

Usage::

    check_test_skips.py [--root DIR] [--baseline FILE] [--tighten] [--empty]
    check_test_skips.py --write-baseline --reason TEXT [--force]
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _baseline as bl

_HERE = Path(__file__).resolve().parent

TEST_PATH = re.compile(
    r'(^|/)(tests?|__tests__|e2e|spec)/|(^|/)test_[^/]*$|_test\.[a-z]+$|\.(test|spec)\.[a-z]+$'
)
RULES = (
    (
        re.compile(r'\.py$'),
        re.compile(
            r'mark\.(skip|skipif|xfail)\b|pytest\.(skip|xfail|importorskip)\('
            r'|unittest\.(skip\w*|expectedFailure)|\bskipTest\('
        ),
    ),
    (re.compile(r'\.rs$'), re.compile(r'#\[ignore\b')),
    (
        re.compile(r'\.(ts|tsx|js|jsx|mjs)$'),
        re.compile(r'\.(skip|skipIf|todo)\(|\bxit\(|\bxdescribe\('),
    ),
)


def tracked_files(root: Path) -> list[str]:
    """Tracked paths; a failing ``git ls-files`` is a ``ScanError`` (never an empty pass)."""
    out = subprocess.run(
        ['git', '-C', str(root), 'ls-files', '-z'], capture_output=True, check=False
    )
    if out.returncode != 0:
        msg = f'git ls-files failed in {root}: {out.stderr.decode(errors="replace").strip()}'
        raise bl.ScanError(msg)
    return [p for p in out.stdout.decode().split('\0') if p]


def scan(root: Path) -> dict[str, int]:
    """Skip sites per tracked test file. An unreadable file raises ``ScanError``."""
    found: dict[str, int] = {}
    for rel in tracked_files(root):
        if not TEST_PATH.search(rel):
            continue
        pattern = next((rx for ext, rx in RULES if ext.search(rel)), None)
        if pattern is None:
            continue
        try:
            text = (root / rel).read_text(encoding='utf-8', errors='replace')
        except OSError as exc:
            msg = f'cannot read {rel}: {exc}'
            raise bl.ScanError(msg) from exc
        hits = sum(1 for line in text.splitlines() if pattern.search(line))
        if hits:
            found[rel] = hits
    return found


def main(argv: list[str] | None = None) -> int:
    """Command-line entry; returns the process exit code."""
    return bl.run_scan_guard(
        argv,
        doc=__doc__ or '',
        here=_HERE,
        marker='scripts/guards/_baseline.py',
        baseline_name='test_skips.txt',
        scan=scan,
        unit='skip site(s)',
        heading='ERROR: skipped, ignored or xfail tests may only fall in number',
        ok_message=lambda f: (
            f'test skips: {sum(f.values())} skip site(s) in {len(f)} file(s), none over the baseline'
        ),
    )


if __name__ == '__main__':
    sys.exit(main())
