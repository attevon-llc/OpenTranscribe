#!/usr/bin/env python3
"""Guard: no private identifier and no cloud-vendor name where they must not appear.

Two rule sets over ``git ls-files``, or over the files given as arguments (the commit-stage hook
passes the staged ones; the push stage and CI give none and walk the whole tree). With files, an
allowlist line is judged only for the paths given:

* ``private-name``, every tracked file, no directory exempt:
  (a) the literal private username that this repo once leaked (issue #874), stored base64-encoded
  below so the tree does not spell it; git history still holds it and is not rewritten;
  (b) the generic ``user@<private IPv4>`` shape, except the documented placeholder address.
* ``vendor-name``, only ``backend/app`` and ``frontend/src``: ``clerk`` or ``stripe``, any case.
  The commercial edition lives in a separate repository and layers on through extension seams;
  a vendor noun in the open-source core breaks that. The import contract in
  ``backend/pyproject.toml`` and the guides name the vendors on purpose, outside those two trees.

A path that must hold a match is a line of ``allowlists/naming_leaks.txt``
(``path::rule<TAB>max hits<TAB>reason``). An allowlist line with no match left fails as stale.
There is no baseline: the target is zero. ``--empty`` ignores the allowlist.
Exit 0 clean, 1 findings, 2 unusable input.
"""

from __future__ import annotations

import argparse
import base64
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _baseline as bl

_HERE = Path(__file__).resolve().parent

_PRIVATE_ID = base64.b64decode('c3VwZXJzdHVkaW8=').decode()
_PRIVATE_ID_RE = re.compile(re.escape(_PRIVATE_ID), re.IGNORECASE)
_PRIVATE_IP = (
    r'(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}'
    r'|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}'
    r'|192\.168\.\d{1,3}\.\d{1,3})'
)
_USER_AT_IP_RE = re.compile(r'[A-Za-z0-9._-]+@' + _PRIVATE_IP)
_PLACEHOLDER_IP = '192.168.1.100'
_AT_PRIVATE_PREFIX_RE = re.compile(r'@(?:10|172|192)\.')  # cheap prefilter for the slow rule
_VENDOR_RE = re.compile(r'clerk|stripe', re.IGNORECASE)
_VENDOR_TREES = ('backend/app/', 'frontend/src/')


def _tracked(root: Path) -> list[str]:
    try:
        out = subprocess.run(
            ['git', '-C', str(root), 'ls-files', '-z'],
            capture_output=True,
            check=True,
            timeout=60,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        msg = f'git ls-files failed in {root}: {exc}'
        raise bl.ScanError(msg) from exc
    return [p for p in out.decode('utf-8', 'surrogateescape').split('\0') if p]


def scan(root: Path, files: list[str] | None = None) -> dict[str, int]:
    """Hits per ``path::rule`` over ``files``, or over the tracked files of ``root``."""
    found: dict[str, int] = {}

    def add(rel: str, rule: str, n: int) -> None:
        if n:
            found[f'{rel}::{rule}'] = found.get(f'{rel}::{rule}', 0) + n

    for rel in _tracked(root) if files is None else files:
        path = root / rel
        if not path.is_file() or path.is_symlink():
            continue
        try:
            data = path.read_bytes()
        except OSError as exc:
            msg = f'cannot read {rel}: {exc}'
            raise bl.ScanError(msg) from exc
        if b'\0' in data:
            continue
        text = data.decode('utf-8', 'replace')
        in_vendor_tree = rel.startswith(_VENDOR_TREES)
        if not (
            _PRIVATE_ID_RE.search(text)
            or (_AT_PRIVATE_PREFIX_RE.search(text) and _USER_AT_IP_RE.search(text))
            or (in_vendor_tree and _VENDOR_RE.search(text))
        ):
            continue
        for line in text.splitlines():
            if _PRIVATE_ID_RE.search(line):
                add(rel, 'private-name', 1)
            for m in _USER_AT_IP_RE.finditer(line):
                if not m.group(0).endswith('@' + _PLACEHOLDER_IP):
                    add(rel, 'private-name', 1)
            if in_vendor_tree and _VENDOR_RE.search(line):
                add(rel, 'vendor-name', 1)
    return found


def main(argv: list[str] | None = None) -> int:
    """Run the scan; return the exit code (0 clean, 1 findings, 2 unusable input)."""
    parser = argparse.ArgumentParser(description=(__doc__ or '').split('\n\n')[0])
    parser.add_argument('--root', type=Path, default=None, help='repository root (default: found)')
    parser.add_argument('--allowlist', type=Path, default=None, help='allowlist file')
    parser.add_argument('--empty', action='store_true', help='ignore the allowlist; print all')
    parser.add_argument('files', nargs='*', help='check only these repo-relative files')
    args = parser.parse_args(argv)
    try:
        root = args.root or bl.find_root(_HERE, ('backend/app',))
        allow_path = args.allowlist or _HERE / 'allowlists' / 'naming_leaks.txt'
        allow = {} if args.empty else bl.load(allow_path)
        files = sorted(set(args.files)) if args.files else None
        if files is not None:
            allow = {k: v for k, v in allow.items() if k.split('::', 1)[0] in files}
        findings = scan(root, files)
    except (bl.ScanError, ValueError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    errors = bl.compare(findings, {}, unit='naming leak(s)', allowlist=allow)
    if errors:
        print(
            'private names and cloud-vendor names must not appear here; remove them, or '
            'allowlist the path with a reason in scripts/guards/allowlists/naming_leaks.txt:',
            file=sys.stderr,
        )
        for line in errors:
            print(f'  {line}', file=sys.stderr)
        return 1
    print(f'naming leaks: {sum(findings.values())} hit(s), all allowlisted or none')
    return 0


if __name__ == '__main__':
    sys.exit(main())
