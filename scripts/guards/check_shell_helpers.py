#!/usr/bin/env python3
"""Ratchet guard: logging and exit helpers defined in shell files outside ``scripts/lib/``.

``scripts/lib/log.sh`` is the one home of ``print_info``, ``print_success``, ``print_error``,
``print_warning``, ``print_header``, ``die`` and the rest. A script that defines its own ``die``,
``log``, ``info``, ``ok``, ``fail``, ``bad``, ``err``, ``warn``, ``step``, ``pass``,
``command_exists`` or ``print_*`` level helper is a second copy that drifts. This guard counts such definitions per tracked shell file (``*.sh``) outside
``scripts/lib/`` and records them in ``baselines/shell_helpers.txt``; the counts may only shrink
and a file with no entry may not gain one.

The single-file installer (``setup-opentranscribe.sh``) is downloaded and run alone, so it cannot
source ``scripts/lib/``; its definitions are in ``allowlists/shell_helpers.txt`` with that reason.

A definition is ``name() {`` or ``function name`` at the start of a line. Presentation functions
that are not level helpers (``print_usage``, ``print_summary``, ...) are not counted.

Usage:
    check_shell_helpers.py [--root DIR] [--baseline FILE] [--allowlist FILE] [--tighten]
    check_shell_helpers.py --write-baseline --reason TEXT [--force]
    check_shell_helpers.py --empty
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _baseline as bl

_HERE = Path(__file__).resolve().parent
_GUARDS = Path('scripts') / 'guards'
LIB_PREFIX = 'scripts/lib/'
HELPER_NAMES = (
    r'die|log|info|ok|fail|bad|err|warn|step|pass|command_exists'
    r'|print_(?:info|success|error|warning|warn|header|subheader|step|ok|fail)'
)
_DEFINITION = re.compile(
    rf'^[ \t]*(?:function[ \t]+(?:{HELPER_NAMES})\b|(?:{HELPER_NAMES})[ \t]*\([ \t]*\))'
)


def count_definitions(text: str) -> int:
    """Number of helper definitions in one shell file's text."""
    return sum(1 for line in text.splitlines() if _DEFINITION.match(line))


def _tracked_shell(root: Path) -> list[str]:
    try:
        listed = subprocess.run(
            ['git', 'ls-files', '*.sh'],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        ).stdout.splitlines()
    except (OSError, subprocess.SubprocessError) as exc:
        msg = f'git ls-files did not run: {exc}'
        raise bl.ScanError(msg) from exc
    if not listed:
        msg = 'no tracked shell files found; wrong --root?'
        raise bl.ScanError(msg)
    return [f for f in listed if not f.startswith(LIB_PREFIX)]


def scan(root: Path) -> dict[str, int]:
    """Helper definitions per tracked shell file outside ``scripts/lib/``."""
    found: dict[str, int] = {}
    for rel in _tracked_shell(root):
        try:
            text = (root / rel).read_text(encoding='utf-8')
        except (OSError, UnicodeDecodeError) as exc:
            msg = f'cannot read {rel}: {exc}'
            raise bl.ScanError(msg) from exc
        if n := count_definitions(text):
            found[rel] = n
    return found


def main(argv: list[str] | None = None) -> int:
    """Run the guard and return the process exit code (0 ok, 1 findings, 2 unusable input)."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--root', type=Path, default=None, help='repository root (default: found)')
    parser.add_argument('--baseline', type=Path, default=None, help='baseline file')
    parser.add_argument('--allowlist', type=Path, default=None, help='allowlist file')
    parser.add_argument('--tighten', action='store_true', help='lower values / drop stale entries')
    bl.add_baseline_args(parser)
    args = bl.parse_guard_args(parser, argv)
    try:
        root = args.root or bl.find_root(_HERE, ('opentr.sh',))
        baseline_path = args.baseline or root / _GUARDS / 'baselines' / 'shell_helpers.txt'
        allowlist = bl.load_allowlist(
            args.allowlist or root / _GUARDS / 'allowlists' / 'shell_helpers.txt'
        )
        found = scan(root)
        if args.write_baseline:
            return bl.run_write_baseline(
                args, baseline_path, {k: v for k, v in found.items() if k not in allowlist}
            )
        baseline = bl.load_baseline(args, baseline_path)
    except (bl.ScanError, ValueError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    if args.tighten:
        print(f'tightened {bl.tighten(baseline_path, found, baseline)} line(s)')
        baseline = bl.load_baseline(args, baseline_path)
    errors = bl.compare(found, baseline, unit='helper definition(s)', allowlist=allowlist)
    if not (args.tighten or args.empty) and bl.self_tighten(baseline_path, errors, found, baseline):
        return 1
    if errors:
        print(
            'shell helper definitions outside scripts/lib/ (use scripts/lib/log.sh):',
            file=sys.stderr,
        )
        print('\n'.join(f'  {e}' for e in errors), file=sys.stderr)
        return 1
    print(f'shell helpers ratchet ok: {sum(found.values())} definitions in {len(found)} files')
    return 0


if __name__ == '__main__':
    sys.exit(main())
