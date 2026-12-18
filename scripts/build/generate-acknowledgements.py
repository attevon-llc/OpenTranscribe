#!/usr/bin/env python3
"""Generate the acknowledgements page and the NOTICE block from ``credits.json``, and check them.

One list, ``frontend/src/lib/data/credits.json``, feeds the About view, the docs page
``docs-site/docs/legal/acknowledgements.md`` and a generated block at the end of ``NOTICE``.
Each entry names the licence it claims and where that claim is proven; ``--check`` reads the
proof and fails when it disagrees, so a licence changed at the source cannot go unnoticed.

Proof kinds (``proof.kind``, ``proof.ref``):
    pip       package row of ``security-reports/license-compliance/pinned-requirements-licenses.csv``
    npm       the same file, npm rows (both are the licence gate's own output)
    cargo     ``engine/THIRD_PARTY_LICENSES.md``: the crate sits under that licence's heading
    model     ``engine/models/manifest.toml``: ``license`` of the named set
    vendored  ``NOTICE``: the hand-written text names the project and the licence
    image     the reference is an image in ``docker-compose.yml`` or a file that exists

Usage::

    scripts/build/generate-acknowledgements.py            # rewrite the page and the NOTICE block
    scripts/build/generate-acknowledgements.py --check    # fail on any difference (the hook)

Exit codes: 0 current, 1 a proof disagrees or a generated file is stale, 2 unusable input.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import tomllib
from pathlib import Path

CREDITS = Path('frontend/src/lib/data/credits.json')
PAGE = Path('docs-site/docs/legal/acknowledgements.md')
NOTICE = Path('NOTICE')
LICENCE_CSV = Path('security-reports/license-compliance/pinned-requirements-licenses.csv')
CARGO_LICENCES = Path('engine/THIRD_PARTY_LICENSES.md')
MANIFEST = Path('engine/models/manifest.toml')
COMPOSE = Path('docker-compose.yml')

KINDS = ('pip', 'npm', 'cargo', 'model', 'vendored', 'image')
GROUPS = {
    'ai': 'AI, speech and media',
    'backend': 'Backend and infrastructure',
    'frontend': 'Frontend',
    'queue': 'Queue and task processing',
}
BEGIN = '--- BEGIN GENERATED: acknowledgements (scripts/build/generate-acknowledgements.py) ---'
END = '--- END GENERATED: acknowledgements ---'
_SECTION = re.compile(r'^## .*\(([^()]+)\)\s*$')
_CRATE = re.compile(r'^- (\S+) \S+ \(')
_FIELDS = {'id', 'name', 'url', 'group', 'role', 'licence', 'proof'}


class InputError(Exception):
    """An input file is missing or malformed."""


def _read(root: Path, rel: Path) -> str:
    try:
        return (root / rel).read_text(encoding='utf-8')
    except OSError as exc:
        raise InputError(f'{rel}: {exc.strerror}') from exc


def load_credits(root: Path) -> list[dict]:
    """Read and shape-check the list."""
    try:
        entries = json.loads(_read(root, CREDITS))
    except json.JSONDecodeError as exc:
        raise InputError(f'{CREDITS}: {exc}') from exc
    if not isinstance(entries, list) or not entries:
        raise InputError(f'{CREDITS}: expected a non-empty list')
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != _FIELDS:
            raise InputError(f'{CREDITS}: each entry has exactly {sorted(_FIELDS)}: {entry!r}')
        if entry['id'] in seen:
            raise InputError(f'{CREDITS}: duplicate id {entry["id"]}')
        seen.add(entry['id'])
        proof = entry['proof']
        if entry['group'] not in GROUPS or proof.get('kind') not in KINDS or not proof.get('ref'):
            raise InputError(f'{CREDITS}: {entry["id"]}: bad group or proof')
        if not entry['url'].startswith('https://'):
            raise InputError(f'{CREDITS}: {entry["id"]}: url must be https')
    return entries


def _licence_rows(root: Path) -> dict[tuple[str, str], str]:
    text = _read(root, LICENCE_CSV)
    rows = csv.DictReader(text.splitlines())
    return {(r['ecosystem'], r['package'].lower()): r['license'] for r in rows}


def _cargo_licences(root: Path) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    current = ''
    for line in _read(root, CARGO_LICENCES).splitlines():
        section = _SECTION.match(line)
        if section:
            current = section.group(1)
        crate = _CRATE.match(line)
        if crate and current:
            found.setdefault(crate.group(1), set()).add(current)
    return found


def _manifest_licences(root: Path) -> dict[str, str]:
    try:
        sets = tomllib.loads(_read(root, MANIFEST)).get('sets', {})
    except tomllib.TOMLDecodeError as exc:
        raise InputError(f'{MANIFEST}: {exc}') from exc
    return {name: str(body.get('license', '')) for name, body in sets.items()}


def verify(root: Path, entries: list[dict]) -> list[str]:
    """Return one message per entry whose licence its proof does not confirm."""
    rows, crates = _licence_rows(root), _cargo_licences(root)
    models, notice = _manifest_licences(root), _read(root, NOTICE)
    compose = _read(root, COMPOSE)
    problems: list[str] = []
    for entry in entries:
        kind, ref, claimed = entry['proof']['kind'], entry['proof']['ref'], entry['licence']
        if kind in ('pip', 'npm'):
            actual = rows.get((kind, ref.lower()))
            ok = actual == claimed
            detail = f'{LICENCE_CSV} says {actual!r}'
        elif kind == 'cargo':
            actual = crates.get(ref)
            ok = actual is not None and claimed in actual
            detail = f'{CARGO_LICENCES} says {sorted(actual) if actual else None}'
        elif kind == 'model':
            actual = models.get(ref)
            ok = actual == claimed
            detail = f'{MANIFEST} set {ref} says {actual!r}'
        elif kind == 'vendored':
            hand = notice.split(BEGIN)[0]
            ok = ref in hand and claimed in hand
            detail = f'{NOTICE} must name {ref!r} and {claimed!r}'
        else:
            ok = ref in compose or (root / ref).exists()
            detail = f'{ref!r} is neither in {COMPOSE} nor a file'
        if not ok:
            problems.append(f'{entry["id"]}: claims {claimed}; {detail}')
    return problems


def render_page(entries: list[dict]) -> str:
    """Render the docs page."""
    out = [
        '---',
        'title: Acknowledgements',
        'description: The open-source projects, models and services OpenTranscribe is built on, with their licences and where each licence is proven',
        '---',
        '',
        '<!-- Generated by scripts/build/generate-acknowledgements.py from',
        'frontend/src/lib/data/credits.json. Do not edit by hand. -->',
        '',
        'OpenTranscribe is built on the projects below. The list is the one the About view shows;',
        'each licence is checked against its source (the licence reports, the engine licence file,',
        'the model manifest, `NOTICE` or the compose file) whenever the list or a source changes.',
        'Terms that are not permissive are explained on [Third-party licenses](./third-party-licenses.md).',
    ]
    for group, title in GROUPS.items():
        rows = [e for e in entries if e['group'] == group]
        if not rows:
            continue
        out += [
            '',
            f'## {title}',
            '',
            '| Project | Role | Licence | Proven by |',
            '|---|---|---|---|',
        ]
        out += [
            f'| [{e["name"]}]({e["url"]}) | {e["role"]} | {e["licence"]} | {e["proof"]["kind"]} |'
            for e in rows
        ]
    return '\n'.join(out) + '\n'


def render_notice_block(entries: list[dict]) -> str:
    """Render the generated block that ends ``NOTICE``."""
    lines = [
        BEGIN,
        'The projects below are credited in the About view and on the acknowledgements page.',
    ]
    lines += [f'- {e["name"]} ({e["role"]}), {e["licence"]}: {e["url"]}' for e in entries]
    lines.append(END)
    return '\n'.join(lines) + '\n'


def render_notice(current: str, entries: list[dict]) -> str:
    """Return ``NOTICE`` with its generated block replaced, or appended on first use."""
    block = render_notice_block(entries)
    if BEGIN in current:
        head, _, rest = current.partition(BEGIN)
        _, _, tail = rest.partition(END + '\n')
        return head + block + tail
    return current.rstrip('\n') + '\n\n' + block


def main(argv: list[str] | None = None) -> int:
    """Entry point."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        '--check', action='store_true', help='fail on any difference, write nothing'
    )
    parser.add_argument(
        '--root', type=Path, default=Path(__file__).resolve().parents[2], help='repository root'
    )
    args = parser.parse_args(argv)
    try:
        entries = load_credits(args.root)
        problems = verify(args.root, entries)
        wanted = {
            PAGE: render_page(entries),
            NOTICE: render_notice(_read(args.root, NOTICE), entries),
        }
        stale = [
            str(p)
            for p, text in wanted.items()
            if not (args.root / p).is_file() or _read(args.root, p) != text
        ]
    except InputError as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    for message in problems:
        print(f'licence mismatch: {message}', file=sys.stderr)
    if problems:
        return 1
    if args.check:
        for path in stale:
            print(f'stale: {path}; run scripts/build/generate-acknowledgements.py', file=sys.stderr)
        return 1 if stale else 0
    for path, text in wanted.items():
        (args.root / path).write_text(text, encoding='utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main())
