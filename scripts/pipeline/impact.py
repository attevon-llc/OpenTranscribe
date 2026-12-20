"""Changed paths to ``check`` legs, from ``impact.toml``.

The pattern is Turborepo's inputs model (a task runs when one of its inputs changed,
https://turborepo.com/docs/crafting-your-repository/caching) over the paths ``git diff
--name-only`` reports against the merge-base (https://git-scm.com/docs/git-diff). The glob
translation is here because ``glob.translate`` needs Python 3.13 and the host runs 3.12.

Imported by ``cli.py`` and run as a script by the ``check`` legs (stdlib only, no relative imports):

    python3 scripts/pipeline/impact.py files [--under PREFIX] [--strip]   # changed files that exist
    python3 scripts/pipeline/impact.py legs                               # the legs they select
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from functools import cache
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
#: Runs whenever anything changed: the hooks on the changed files.
HOOKS_LEG = 'check-hooks'
ALL_AREAS = '*'


class ImpactError(ValueError):
    """``impact.toml`` is malformed."""


@cache
def glob_regex(glob: str) -> re.Pattern[str]:
    """A repo-relative glob as a regex: ``**`` crosses folders, ``*`` and ``?`` stay in one."""
    out: list[str] = []
    i = 0
    while i < len(glob):
        if glob.startswith('**/', i):
            out.append('(?:.*/)?')
            i += 3
        elif glob.startswith('**', i):
            out.append('.*')
            i += 2
        elif glob[i] == '*':
            out.append('[^/]*')
            i += 1
        elif glob[i] == '?':
            out.append('[^/]')
            i += 1
        else:
            out.append(re.escape(glob[i]))
            i += 1
    return re.compile(''.join(out))


def matches(path: str, glob: str) -> bool:
    """True when the whole of ``path`` matches ``glob``."""
    return glob_regex(glob).fullmatch(path) is not None


@dataclass(frozen=True)
class Impact:
    """The parsed ``impact.toml``."""

    areas: dict[str, tuple[str, ...]]
    folders: dict[str, str]
    #: (glob, area or None for the path's own folder area)
    globals_: tuple[tuple[str, str | None], ...]
    #: (globs, legs)
    rules: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...]

    def area_of(self, path: str) -> str | None:
        """The area of a path's top folder, or None."""
        return self.folders.get(path.split('/', 1)[0]) if '/' in path else None

    def legs_for(self, path: str) -> set[str]:
        """The legs one changed path selects (hooks not included)."""
        legs: set[str] = set()
        ruled = False
        for globs, rule_legs in self.rules:
            if any(matches(path, g) for g in globs):
                ruled = True
                legs.update(rule_legs)
        for glob, area in self.globals_:
            if not matches(path, glob):
                continue
            ruled = True
            target = area or self.area_of(path)
            if target == ALL_AREAS or target is None:
                legs.update(leg for full in self.areas.values() for leg in full)
            else:
                legs.update(self.areas.get(target, ()))
        if not ruled:
            area = self.area_of(path)
            if area is not None:
                legs.update(self.areas.get(area, ()))
        return legs

    def select(self, paths: list[str]) -> set[str]:
        """The legs the changed ``paths`` select; nothing when nothing changed."""
        if not paths:
            return set()
        selected = {HOOKS_LEG}
        for path in paths:
            selected |= self.legs_for(path)
        return selected

    def known_legs(self) -> set[str]:
        """Every leg id the map can select."""
        named = {leg for full in self.areas.values() for leg in full}
        for _, rule_legs in self.rules:
            named.update(rule_legs)
        return named | {HOOKS_LEG}


def load(path: Path = HERE / 'impact.toml') -> Impact:
    """Parse ``impact.toml``; a table that names an unknown area is an error."""
    raw = tomllib.loads(path.read_text(encoding='utf-8'))
    areas = {k: tuple(v) for k, v in raw.get('areas', {}).items()}
    folders = dict(raw.get('folders', {}))
    unknown = sorted({a for a in folders.values() if a not in areas})
    globals_ = tuple((g['glob'], g.get('area')) for g in raw.get('global', []))
    unknown += sorted({a for _, a in globals_ if a and a != ALL_AREAS and a not in areas})
    if unknown:
        raise ImpactError(f'{path}: unknown area(s) {", ".join(unknown)}')
    rules = tuple((tuple(r['globs']), tuple(r['legs'])) for r in raw.get('rule', []))
    return Impact(areas, folders, globals_, rules)


def _git(repo: Path, *args: str) -> str | None:
    done = subprocess.run(['git', *args], cwd=repo, capture_output=True, text=True, check=False)
    return done.stdout.strip() if done.returncode == 0 else None


def merge_base(repo: Path = REPO, environ: dict[str, str] | None = None) -> str:
    """The commit the branch is measured from: ``OT_CHECK_BASE``, else the upstream, else HEAD.

    With neither a base nor an upstream (a local-only branch) only the working tree counts.
    """
    env = os.environ if environ is None else environ
    for ref in (env.get('OT_CHECK_BASE'), '@{u}', 'origin/HEAD'):
        if ref and (base := _git(repo, 'merge-base', 'HEAD', ref)):
            return base
    return 'HEAD'


def changed_paths(repo: Path = REPO, base: str | None = None) -> list[str]:
    """Repo-relative paths changed since ``base``: commits, staged and unstaged edits, untracked files."""
    base = base or merge_base(repo)
    tracked = _git(repo, 'diff', '--name-only', '--no-renames', base) or ''
    untracked = _git(repo, 'ls-files', '--others', '--exclude-standard') or ''
    return sorted({p for p in (*tracked.splitlines(), *untracked.splitlines()) if p})


def existing(paths: list[str], repo: Path = REPO) -> list[str]:
    """The changed paths that are still files (a deleted file cannot be linted or related)."""
    return [p for p in paths if (repo / p).is_file()]


def restrict(ids: list[str], paths: list[str], impact: Impact) -> list[str]:
    """The check legs ``ids`` that the changed ``paths`` select, in the order given.

    A leg the map does not name is never filtered out (a table with its own legs runs them all).
    """
    chosen = impact.select(paths)
    known = impact.known_legs()
    return [i for i in ids if i in chosen or i not in known]


def main(argv: list[str] | None = None) -> int:
    """``files`` and ``legs`` for the check legs' command lines."""
    parser = argparse.ArgumentParser(prog='impact.py', description=__doc__.split('\n')[0])
    sub = parser.add_subparsers(dest='cmd', required=True)
    files = sub.add_parser('files', help='changed files that exist, one per line')
    files.add_argument('--under', default='', help='only paths below this folder')
    files.add_argument('--strip', action='store_true', help='print them relative to --under')
    sub.add_parser('legs', help='the legs the changed paths select')
    args = parser.parse_args(argv)
    paths = changed_paths()
    if args.cmd == 'legs':
        sys.stdout.write(''.join(f'{leg}\n' for leg in sorted(load().select(paths))))
        return 0
    prefix = args.under.rstrip('/') + '/' if args.under else ''
    for path in existing(paths):
        if path.startswith(prefix):
            sys.stdout.write((path[len(prefix) :] if args.strip else path) + '\n')
    return 0


if __name__ == '__main__':
    sys.exit(main())
