#!/usr/bin/env python3
"""Print the user-facing contract surface of an install tree, one entry per line.

The surface is what an existing install can rely on across an upgrade (plan 04, contracts
C2, C3, C4 and C10):

    c2.subcommand <name>   a subcommand of opentranscribe.sh (an arm of its main dispatcher)
    c2.flag <flag>         a flag opentranscribe.sh or scripts/lib/common.sh parses or documents
    c3.flag <flag>         a flag setup-opentranscribe.sh parses
    c3.env <NAME>          an OPENTRANSCRIBE_* name setup-opentranscribe.sh reads
    c4.base-file <name>    the compose file the user chain starts with
    c4.project-name <v>    the `name:` of the base file ("-" when the directory sets it)
    c10.volume <name>      a named volume of the base file (data a user keeps)
    c10.bind <path>        a host directory the base file mounts (first path component)

Entries are plain text so a snapshot diffs cleanly and a missing entry names itself. The
extractors read text, never run it, and need no Docker.

Usage:
    contract_surface.py --manager F [--common F] [--setup F] [--compose F]
    contract_surface.py --tree DIR          # the same, from a checkout or an install dir
    contract_surface.py --git-ref REF [--repo DIR]   # the same, read from a git tag
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

import yaml

# The main dispatcher of opentranscribe.sh: `case "${1:-help}" in` ... first column-0 `esac`.
_DISPATCH_OPEN = re.compile(r'^case "\$\{1:-help\}" in\s*$')
_ARM = re.compile(r'^ {4}([A-Za-z-][A-Za-z0-9|_ -]*)\)')
# A case pattern made only of flags: `--yes|-y)`, `--version)`.
_FLAG_PATTERN = re.compile(r'^\s*((?:-{1,2}[A-Za-z0-9][A-Za-z0-9-]*(?:=\*)?\s*\|?\s*)+)\)')
_FLAG = re.compile(r'-{1,2}[A-Za-z][A-Za-z0-9-]*')
# A line that tells the user how to run the manager: its `--flag` words are documented flags.
_USAGE_ECHO = re.compile(r'^\s*echo (?:-e )?".*(?:opentranscribe\.sh|frontend_cmd)[^"]*')
_USAGE_FLAG = re.compile(r'(?:^|[ (\[|])(-{2}[a-z][a-z0-9-]*)')
_OT_ENV = re.compile(r'\bOPENTRANSCRIBE_[A-Z0-9_]+\b')
_DEFAULT_SOURCE = re.compile(r'\$\{[A-Za-z_][A-Za-z0-9_]*:-([^}]*)\}')


def _pattern_flags(text: str) -> set[str]:
    found: set[str] = set()
    for line in text.splitlines():
        m = _FLAG_PATTERN.match(line)
        if m:
            found.update(_FLAG.findall(m.group(1)))
    return found


def _usage_flags(text: str) -> set[str]:
    found: set[str] = set()
    for line in text.splitlines():
        if _USAGE_ECHO.match(line):
            found.update(_USAGE_FLAG.findall(line))
    return found


def manager_surface(manager: str, common: str = '') -> set[str]:
    """C2: subcommands and flags of opentranscribe.sh (and the helper it sources)."""
    entries: set[str] = set()
    in_dispatch = False
    for line in manager.splitlines():
        if not in_dispatch:
            in_dispatch = bool(_DISPATCH_OPEN.match(line))
            continue
        if line.startswith('esac'):
            break
        arm = _ARM.match(line)
        if arm:
            for name in (part.strip() for part in arm.group(1).split('|')):
                kind = 'flag' if name.startswith('-') else 'subcommand'
                entries.add(f'c2.{kind} {name}')
    for text in (manager, common):
        for flag in _pattern_flags(text) | _usage_flags(text):
            entries.add(f'c2.flag {flag}')
    return entries


def installer_surface(setup: str) -> set[str]:
    """C3: flags and OPENTRANSCRIBE_* names of setup-opentranscribe.sh."""
    entries = {f'c3.flag {flag}' for flag in _pattern_flags(setup)}
    entries.update(f'c3.env {name}' for name in _OT_ENV.findall(setup))
    return entries


def _bind_root(mount: str) -> str | None:
    """`${MODEL_CACHE_DIR:-./models}/x:/ml` -> `./models`; a source outside `./` -> None.

    Defaults are resolved first: `${VAR:-x}` holds a colon, so splitting first cuts it in half.
    """
    resolved = _DEFAULT_SOURCE.sub(lambda m: m.group(1), mount)
    if ':' not in resolved:
        return None
    source = resolved.split(':', 1)[0]
    if not source.startswith('./'):
        return None
    return './' + source[2:].split('/', 1)[0]


def compose_surface(compose: str) -> set[str]:
    """C4 and C10: the base file's identity, its named volumes and its host bind roots."""
    doc = yaml.safe_load(compose) or {}
    entries = {
        'c4.base-file docker-compose.yml',
        f'c4.project-name {doc.get("name") or "-"}',
    }
    for key, spec in (doc.get('volumes') or {}).items():
        entries.add(f'c10.volume {(spec or {}).get("name") or key}')
    for service in (doc.get('services') or {}).values():
        for mount in (service or {}).get('volumes') or []:
            root = _bind_root(mount) if isinstance(mount, str) else None
            if root:
                entries.add(f'c10.bind {root}')
    return entries


def surface(manager: str, common: str, setup: str, compose: str) -> list[str]:
    """The whole surface of an install, sorted: C2, C3, C4 and C10 entries."""
    return sorted(
        manager_surface(manager, common) | installer_surface(setup) | compose_surface(compose)
    )


#: The concerns scripts/lib/common.sh sources from beside itself since they were split out of it; a
#: release before the split has none of them and contributes nothing.
COMMON_MODULES = ('pg-restore.sh', 'stack-health.sh', 'voiceprint-backup.sh', 'backup.sh')


def _read(path: Path) -> str:
    return path.read_text(encoding='utf-8') if path.is_file() else ''


def _git_show(repo: Path, ref: str, path: str) -> str:
    out = subprocess.run(
        ['git', '-C', str(repo), 'show', f'{ref}:{path}'],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return out.stdout if out.returncode == 0 else ''


def main(argv: list[str] | None = None) -> int:
    """Print the surface of the files named on the command line; 2 when none could be read."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument('--tree', type=Path, help='checkout or install directory')
    ap.add_argument('--git-ref', help='read the four files from this git ref')
    ap.add_argument('--repo', type=Path, default=Path.cwd(), help='repository for --git-ref')
    ap.add_argument('--manager', type=Path)
    ap.add_argument('--common', type=Path)
    ap.add_argument('--setup', type=Path)
    ap.add_argument('--compose', type=Path)
    args = ap.parse_args(argv)

    names = {
        'manager': 'opentranscribe.sh',
        'common': 'scripts/lib/common.sh',
        'setup': 'setup-opentranscribe.sh',
        'compose': 'docker-compose.yml',
    }
    old_common = 'scripts/common.sh'  # move-map: keep (where a release before 0.7.0 has it)
    if args.git_ref:
        text = {k: _git_show(args.repo, args.git_ref, v) for k, v in names.items()}
        text['common'] = text['common'] or _git_show(args.repo, args.git_ref, old_common)
    elif args.tree:
        text = {k: _read(args.tree / v) for k, v in names.items()}
        text['common'] = text['common'] or _read(args.tree / old_common)
    else:
        text = {k: _read(getattr(args, k)) if getattr(args, k) else '' for k in names}
    modules = [f'scripts/lib/{m}' for m in COMMON_MODULES]
    if args.git_ref:
        text['common'] += '\n'.join(_git_show(args.repo, args.git_ref, m) for m in modules)
    elif args.tree:
        text['common'] += '\n'.join(_read(args.tree / m) for m in modules)
    elif args.common:
        text['common'] += '\n'.join(_read(args.common.parent / Path(m).name) for m in modules)
    if not text['manager'] and not text['setup'] and not text['compose']:
        print('nothing to read: no manager, installer or compose file found', file=sys.stderr)
        return 2
    print('\n'.join(surface(text['manager'], text['common'], text['setup'], text['compose'])))
    return 0


if __name__ == '__main__':
    sys.exit(main())
