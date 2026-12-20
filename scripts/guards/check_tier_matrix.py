#!/usr/bin/env python3
"""Every test file and pytest marker belongs to a tier of ``scripts/guards/tiers.toml``.

A tier names what runs it and what it needs, so a test with no tier is a failure and not a silent
omission. Checks (no baseline; fix the file):

* every tracked test file matches a ``paths`` glob of some tier;
* every ``paths`` glob matches at least one tracked file (a stale glob fails);
* every tier has a non-empty ``description`` and ``runs`` and a ``needs`` list;
* every marker registered in the ``markers`` of ``pyproject.toml``, ``backend/pyproject.toml`` or
  ``backend/tests/e2e/pytest.ini`` is named by a tier, and every tier marker is registered in one;
* the ``gpu`` tier exists and names a device leg, so a device test cannot pass by not running.

Glob rules: ``**`` crosses directories, ``*`` does not. Pass ``--ids FILE`` to also require that
every pytest node id in FILE (from ``pytest --collect-only -q``) lies under some tier path.
Pass ``--junit DIR...`` (after a finished prep and round) to print every test id with no
non-skipped result in any junit file under the directories, minus the ids listed in the
``--round-only FILE`` (one id per line, ``classname::name``); it exits 1 when any id is printed.
Exit codes: 0 clean, 1 a finding, 2 unusable input (missing or unparseable file, no git).
"""

from __future__ import annotations

import argparse
import configparser
import re
import subprocess
import sys
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _baseline as bl

_HERE = Path(__file__).resolve().parent
TEST_CODE = re.compile(r'\.(py|rs|go|ts|tsx|js|jsx|mjs|java|kt|swift)$')
TEST_PATH = re.compile(
    r'(^|/)(tests?|__tests__|e2e|spec)/|(^|/)test_[^/]*$|_test\.[a-z]+$|\.(test|spec)\.[a-z]+$'
)
TOML_MARKER_FILES = ('pyproject.toml', 'backend/pyproject.toml')
INI_MARKER_FILES = ('backend/tests/e2e/pytest.ini',)


def glob_re(pattern: str) -> re.Pattern[str]:
    """Compile a tier path glob: ``**`` crosses directories, ``*`` and ``?`` do not."""
    out, i = '', 0
    while i < len(pattern):
        if pattern.startswith('**/', i):
            out += '(?:.*/)?'
            i += 3
        elif pattern.startswith('**', i):
            out += '.*'
            i += 2
        elif pattern[i] == '*':
            out += '[^/]*'
            i += 1
        elif pattern[i] == '?':
            out += '[^/]'
            i += 1
        else:
            out += re.escape(pattern[i])
            i += 1
    return re.compile(f'^{out}$')


def tracked_files(root: Path) -> list[str]:
    """Tracked paths; a failing ``git ls-files`` is a ``ScanError``."""
    out = subprocess.run(
        ['git', '-C', str(root), 'ls-files', '-z'], capture_output=True, check=False
    )
    if out.returncode != 0:
        msg = f'git ls-files failed in {root}: {out.stderr.decode(errors="replace").strip()}'
        raise bl.ScanError(msg)
    return [p for p in out.stdout.decode().split('\0') if p]


def registered_markers(root: Path) -> set[str]:
    """Marker names registered in the three places pytest reads them from."""
    names: set[str] = set()
    try:
        for rel in TOML_MARKER_FILES:
            data = tomllib.loads((root / rel).read_text(encoding='utf-8'))
            raw = data.get('tool', {}).get('pytest', {}).get('ini_options', {}).get('markers', [])
            names |= {m.split(':')[0].strip() for m in raw if m.strip()}
        for rel in INI_MARKER_FILES:
            parser = configparser.ConfigParser(interpolation=None)
            parser.read_string((root / rel).read_text(encoding='utf-8'))
            raw_ini = parser.get('pytest', 'markers', fallback='')
            names |= {ln.split(':')[0].strip() for ln in raw_ini.splitlines() if ln.strip()}
    except (OSError, tomllib.TOMLDecodeError, configparser.Error) as exc:
        msg = f'cannot read the pytest marker registrations: {exc}'
        raise bl.ScanError(msg) from exc
    return names


def load_tiers(root: Path) -> dict[str, dict]:
    """The ``[tier.*]`` tables of ``scripts/guards/tiers.toml``."""
    path = root / 'scripts/guards/tiers.toml'
    try:
        tiers: dict[str, dict] = tomllib.loads(path.read_text(encoding='utf-8')).get('tier', {})
    except (OSError, tomllib.TOMLDecodeError) as exc:
        msg = f'cannot read {path}: {exc}'
        raise bl.ScanError(msg) from exc
    return tiers


def find_errors(root: Path, ids_file: Path | None) -> list[str]:
    """Every way the tiers fail to cover the tests and markers, sorted."""
    files = tracked_files(root)
    tests = [f for f in files if TEST_PATH.search(f) and TEST_CODE.search(f)]
    tiers = load_tiers(root)
    errors: list[str] = []
    globs: dict[str, list[re.Pattern[str]]] = {}
    tier_markers: set[str] = set()
    for name, tier in tiers.items():
        errors += [
            f'tier {name}: `{field}` is empty (say what runs it)'
            for field in ('description', 'runs')
            if not str(tier.get(field, '')).strip()
        ]
        if 'needs' not in tier:
            errors.append(f'tier {name}: no `needs` list (use [] when it needs nothing)')
        globs[name] = [glob_re(p) for p in tier.get('paths', [])]
        tier_markers |= set(tier.get('markers', []))
        errors += [
            f'tier {name}: path {pattern!r} matches no tracked file (stale)'
            for pattern, rx in zip(tier.get('paths', []), globs[name], strict=True)
            if not any(rx.match(f) for f in files)
        ]
    if 'gpu' not in tiers:
        errors.append('no `gpu` tier: a device test must name the leg that has the card')
    elif 'leg' not in str(tiers['gpu'].get('runs', '')):
        errors.append('tier gpu: `runs` must name the leg that has the card')
    all_rx = [rx for rxs in globs.values() for rx in rxs]
    errors += [
        f'{t}: test file belongs to no tier' for t in tests if not any(r.match(t) for r in all_rx)
    ]
    registered = registered_markers(root)
    errors += [
        f'marker {m!r} is registered but no tier names it'
        for m in sorted(registered - tier_markers)
    ]
    errors += [
        f'tier marker {m!r} is not registered in any pytest config'
        for m in sorted(tier_markers - registered)
    ]
    if ids_file is not None:
        try:
            lines = ids_file.read_text(encoding='utf-8').splitlines()
        except OSError as exc:
            msg = f'cannot read {ids_file}: {exc}'
            raise bl.ScanError(msg) from exc
        errors += [
            f'{ln.strip()}: collected test belongs to no tier'
            for ln in lines
            if '::' in ln and not any(r.match(ln.split('::')[0].strip()) for r in all_rx)
        ]
    return sorted(set(errors))


def never_run_ids(junit_dirs: list[Path], round_only: Path | None) -> list[str]:
    """Test ids that appear in the junit files but never with a non-skipped result."""
    # Imported here: the default mode runs under the bare system python3 of the hook, which has no
    # defusedxml; only the --junit mode (run from the project venv) needs it.
    from defusedxml.ElementTree import ParseError
    from defusedxml.ElementTree import parse as parse_xml

    seen: set[str] = set()
    ran: set[str] = set()
    for directory in junit_dirs:
        if not directory.is_dir():
            msg = f'{directory} is not a directory'
            raise bl.ScanError(msg)
        for xml in sorted(directory.rglob('*.xml')):
            try:
                root = parse_xml(xml).getroot()
            except (OSError, ParseError) as exc:
                msg = f'cannot read junit file {xml}: {exc}'
                raise bl.ScanError(msg) from exc
            for case in root.iter('testcase'):
                test_id = f'{case.get("classname", "")}::{case.get("name", "")}'
                seen.add(test_id)
                if case.find('skipped') is None:
                    ran.add(test_id)
    allowed: set[str] = set()
    if round_only is not None:
        try:
            lines = round_only.read_text(encoding='utf-8').splitlines()
        except OSError as exc:
            msg = f'cannot read {round_only}: {exc}'
            raise bl.ScanError(msg) from exc
        allowed = {ln.strip() for ln in lines if ln.strip() and not ln.startswith('#')}
    return sorted(seen - ran - allowed)


def main(argv: list[str] | None = None) -> int:
    """Command-line entry; returns the process exit code."""
    parser = argparse.ArgumentParser(description=(__doc__ or '').strip().splitlines()[0])
    parser.add_argument('--root', type=Path, default=None, help='repository root (default: found)')
    parser.add_argument('--ids', type=Path, default=None)
    parser.add_argument('--junit', type=Path, nargs='+', default=None, metavar='DIR')
    parser.add_argument('--round-only', type=Path, default=None, metavar='FILE')
    args = parser.parse_args(argv)
    if args.junit is not None:
        try:
            skipped = never_run_ids(args.junit, args.round_only)
        except bl.ScanError as exc:
            print(f'error: {exc}', file=sys.stderr)
            return 2
        print('\n'.join(skipped))
        return 1 if skipped else 0
    try:
        root = args.root or bl.find_root(_HERE, ('scripts/guards/_baseline.py',))
        errors = find_errors(root, args.ids)
    except bl.ScanError as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    if errors:
        print('ERROR: the tier matrix does not cover the tests', file=sys.stderr)
        for line in errors:
            print(f'  {line}', file=sys.stderr)
        return 1
    print('tier matrix: every test file and marker has a tier')
    return 0


if __name__ == '__main__':
    sys.exit(main())
