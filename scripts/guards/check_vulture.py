#!/usr/bin/env python3
"""Guard: no new unused code (vulture, min confidence 60) in production sources.

Runs vulture over ``backend/app backend/scripts scripts .claude/skills engine/crates``. Tests are
not scanned, so code used only by tests is reported: production code with no production caller is
dead. Routes, celery tasks, validators, signal handlers, event listeners and Locust tasks/hooks are
registered by decorator and are ignored.

Only the kinds ``function``, ``method``, ``class`` and ``import`` are ratcheted. Variables,
attributes and properties are out of scope: at this confidence vulture cannot tell an ORM
column assignment, a settings constant or a pydantic field from a dead name, so those
findings are noise rather than debt. A reviewed false positive goes into
``scripts/guards/vulture_whitelist.py`` under a comment block tagged ``[extension-seam]``, ``[test-observation]``,
``[framework-dispatch]`` or ``[operator-entrypoint]`` plus a written reason (enforced by ``whitelist_problems``); that file is passed to
vulture as an extra path so its names count as used.

A whitelisted name must still be needed. A second run leaves the whitelist out, and a name in
it that vulture then does not report (deleted, renamed, or called by now) is a stale entry,
``scripts/guards/vulture_whitelist.py::whitelist::<name>``: delete the line. The stale names
found when this check landed are in ``baselines/vulture_whitelist_stale.txt``.

Findings that existed when the guard landed live in ``baselines/vulture.txt`` as
``path::kind::name``; the file can only shrink (see ``_baseline.py``). Any vulture failure,
a version other than the pinned one, or an unparsable file fails closed (exit 2).

Inside a commit hook the two scans come from per-file facts cached by content
(``_vulture_facts.py``), so only changed files are parsed; see ``_verdict_cache.py`` for when the
cache is off and the plain ``vulture`` command runs.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _baseline
import _verdict_cache
import _vulture_facts

REPO_ROOT = Path(__file__).resolve().parents[2]
BASELINE_PATH = REPO_ROOT / 'scripts' / 'guards' / 'baselines' / 'vulture.txt'
STALE_BASELINE_PATH = REPO_ROOT / 'scripts' / 'guards' / 'baselines' / 'vulture_whitelist_stale.txt'
WHITELIST = 'scripts/guards/vulture_whitelist.py'
#: The whitelist sits under the ``scripts`` target, so leaving it out takes an exclude pattern.
WHITELIST_GLOB = '*/guards/vulture_whitelist.py'
STALE_KIND = 'whitelist'
TARGETS = ('backend/app', 'backend/scripts', 'scripts', '.claude/skills', 'engine/crates')
# Generated code: grpcio-tools stubs (scripts/build/gen-engine-proto.sh) define servicers and
# registration helpers that are dispatched by gRPC, never called by name in this tree.
EXCLUDE = ('*/engine_client/_gen/*',)
PINNED_VULTURE = '2.16'
MIN_CONFIDENCE = '60'
IGNORE_DECORATORS = (
    '@*router.*,@app.*,@celery_app.task,@*.connect,@field_validator,@model_validator,'
    '@computed_field,@event.listens_for,'
    # Locust (scripts/bench/perf/load/locustfile.py) registers tasks and event hooks by decorator.
    '@task,@tag,@events.*'
)
TAGS = (
    '[extension-seam]',
    '[test-observation]',
    '[framework-dispatch]',
    '[operator-entrypoint]',
)
_MIN_REASON_CHARS = 20
_ENTRY = re.compile(r'^\s*_\.(\w+),\s*$')
KINDS = frozenset({'function', 'method', 'class', 'import'})
_FINDING = re.compile(r"^(?P<path>.+?):(?P<line>\d+): unused (?P<kind>[\w ]+?) '(?P<name>.+)' \(")


def _vulture(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # nosec B603 -- fixed argv, our own interpreter
        [sys.executable, '-m', 'vulture', *args],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )


def check_vulture_version(root: Path) -> None:
    """Raise ``ScanError`` unless the vulture in use is exactly the pinned version."""
    proc = _vulture(root, '--version')
    found = proc.stdout.strip()
    if proc.returncode != 0 or found != f'vulture {PINNED_VULTURE}':
        msg = f'vulture {PINNED_VULTURE} required, got {found or proc.stderr.strip()!r}'
        raise _baseline.ScanError(msg)


def whitelist_problems(text: str) -> list[str]:
    """Return one message per whitelist block lacking a tag or a written reason.

    A block is the run of ``#`` comment lines directly above one or more ``_.name,`` entries
    (a blank line or a new comment run after entries starts the next block). The comment text
    must contain one of ``TAGS`` followed by at least ``_MIN_REASON_CHARS`` characters of
    reason; an entry with no comment above it has neither.
    """
    problems: list[str] = []
    comment: list[str] = []
    seen_entry = False
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if stripped.startswith('#'):
            if seen_entry:
                comment, seen_entry = [], False
            comment.append(stripped.lstrip('#').strip())
        elif _ENTRY.match(line):
            if not seen_entry:
                reason = _tagged_reason(' '.join(comment))
                if reason is None:
                    problems.append(
                        f'{WHITELIST}:{number}: block at {stripped!r} needs a comment with one of '
                        f'{", ".join(TAGS)} and a written reason (>= {_MIN_REASON_CHARS} chars)'
                    )
            seen_entry = True
        elif not stripped:
            comment, seen_entry = [], False
    return problems


def _tagged_reason(comment: str) -> str | None:
    for tag in TAGS:
        _, found, after = comment.partition(tag)
        if found and len(after.strip()) >= _MIN_REASON_CHARS:
            return after.strip()
    return None


def _run_scan(root: Path, *, whitelist: bool) -> str:
    """The report of one ``vulture`` command, with or without the whitelist counted."""
    targets = [t for t in TARGETS if (root / t).is_dir()]
    if not targets:
        msg = f'none of the scan targets {TARGETS} exist under {root}'
        raise _baseline.ScanError(msg)
    extra = [WHITELIST] if whitelist and (root / WHITELIST).is_file() else []
    exclude = EXCLUDE if whitelist else (*EXCLUDE, WHITELIST_GLOB)
    proc = _vulture(
        root,
        *targets,
        *extra,
        '--min-confidence',
        MIN_CONFIDENCE,
        '--ignore-decorators',
        IGNORE_DECORATORS,
        '--exclude',
        ','.join(exclude),
    )
    if proc.returncode not in (0, 3):
        msg = (
            f'vulture failed (exit {proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}'
        )
        raise _baseline.ScanError(msg)
    return proc.stdout


def _scan(
    root: Path, *, whitelist: bool, reports: dict[bool, str] | None = None
) -> list[tuple[str, str, str]]:
    """Every vulture finding as (path, kind, name), with or without the whitelist counted.

    ``reports`` holds both reports when they were built from the cache.
    """
    report = _run_scan(root, whitelist=whitelist) if reports is None else reports[whitelist]
    found: list[tuple[str, str, str]] = []
    for raw in report.splitlines():
        match = _FINDING.match(raw)
        if match is None:
            msg = f'unrecognised vulture output: {raw!r}'
            raise _baseline.ScanError(msg)
        found.append((Path(match['path']).as_posix(), match['kind'], match['name']))
    return found


def scan_scope() -> _vulture_facts.Scope:
    """What the cached scan takes from this guard: the same scope and flags as the command."""
    return _vulture_facts.Scope(
        targets=TARGETS,
        exclude=EXCLUDE,
        whitelist=WHITELIST,
        whitelist_glob=WHITELIST_GLOB,
        ignore_decorators=IGNORE_DECORATORS,
        min_confidence=int(MIN_CONFIDENCE),
    )


def findings(root: Path, reports: dict[bool, str] | None = None) -> dict[str, int]:
    """Map ``path::kind::name`` to its occurrence count, class-body fields excluded."""
    found: dict[str, int] = {}
    for path, kind, name in _scan(root, whitelist=True, reports=reports):
        if path == WHITELIST or kind not in KINDS:
            continue
        key = f'{path}::{kind}::{name}'
        found[key] = found.get(key, 0) + 1
    return found


def stale_whitelist(root: Path, reports: dict[bool, str] | None = None) -> dict[str, int]:
    """Map ``<whitelist>::whitelist::<name>`` to 1 for each entry vulture no longer needs.

    An entry is needed while vulture, run without the whitelist, reports its name as unused
    (any kind: a whitelisted attribute or property counts too).
    """
    path = root / WHITELIST
    if not path.is_file():
        return {}
    lines = path.read_text(encoding='utf-8').splitlines()
    names = {match[1] for line in lines if (match := _ENTRY.match(line))}
    reported = {name for _, _, name in _scan(root, whitelist=False, reports=reports)}
    return {f'{WHITELIST}::{STALE_KIND}::{name}': 1 for name in sorted(names - reported)}


def _check(
    args: argparse.Namespace, path: Path, found: dict[str, int], unit: str
) -> list[str] | None:
    """Compare one set of findings with its baseline (tightened on request); None = unusable."""
    try:
        baseline = _baseline.load_baseline(args, path)
    except ValueError as exc:
        sys.stderr.write(f'ERROR: {exc}\n')
        return None
    errors: list[str] = _baseline.compare(found, baseline, unit=unit)
    if args.tighten:
        changed = _baseline.tighten(path, found, baseline) if path.exists() else 0
        sys.stderr.write(f'tightened {changed} baseline line(s) of {path.name}\n')
        errors = [e for e in errors if 'new violation' in e or 'grew past' in e]
    return errors


def main(argv: list[str] | None = None) -> int:
    """Check dead-code findings against the baseline; return non-zero on new ones."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', type=Path, default=BASELINE_PATH)
    parser.add_argument('--stale-baseline', type=Path, default=STALE_BASELINE_PATH)
    parser.add_argument('--tighten', action='store_true', help='Lower baseline values, drop stale.')
    parser.add_argument('--root', type=Path, default=REPO_ROOT)
    _baseline.add_baseline_args(parser)
    args = _baseline.parse_guard_args(parser, argv)

    try:
        check_vulture_version(args.root)
        reports = None
        if _verdict_cache.enabled():
            reports = _vulture_facts.cached_scan(args.root, scan_scope())
        # Two vulture processes (with and without the whitelist) over the same tree: run them
        # side by side. ``result`` is read in this order, so the first scan's error wins.
        with ThreadPoolExecutor(max_workers=2) as pool:
            with_whitelist = pool.submit(findings, args.root, reports)
            without_whitelist = pool.submit(stale_whitelist, args.root, reports)
            found = with_whitelist.result()
            stale = without_whitelist.result()
    except (_baseline.ScanError, SyntaxError, OSError) as exc:
        sys.stderr.write(f'ERROR: {exc}\n')
        return 2
    wl = args.root / WHITELIST
    problems = whitelist_problems(wl.read_text(encoding='utf-8')) if wl.is_file() else []
    if problems:
        sys.stderr.write('ERROR: untagged vulture whitelist block(s).\n')
        for p in problems:
            sys.stderr.write(f'  {p}\n')
        return 1
    if args.write_baseline:
        code: int = _baseline.run_write_baseline(args, args.baseline, found)
        return code
    errors = _check(args, args.baseline, found, 'finding(s)')
    stale_errors = _check(args, args.stale_baseline, stale, 'stale whitelist entry')
    if errors is None or stale_errors is None:
        return 2
    if errors:
        sys.stderr.write(
            'ERROR: unused code. Delete it, or if a framework calls it by name add it to '
            f'{WHITELIST} with the reason.\n'
        )
        for e in errors:
            sys.stderr.write(f'  {e}\n')
    if stale_errors:
        sys.stderr.write(
            f'ERROR: stale entry in {WHITELIST}: vulture does not report the name without the '
            'whitelist, so the line hides nothing. Delete it.\n'
        )
        for e in stale_errors:
            sys.stderr.write(f'  {e}\n')
    return 1 if errors or stale_errors else 0


if __name__ == '__main__':
    sys.exit(main())
