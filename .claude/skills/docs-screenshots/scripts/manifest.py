"""Manifest reading and provenance stamping for capture.py.

The manifest is docs-site/static/img/screenshots/shots.toml, one [[shot]] table per image:
id, file (relative to the screenshots root), pages, route, actions (step strings, see capture.py),
theme, crop, requires (none, llm, watch, mic, grafana or share).
"""

from __future__ import annotations

import csv
import shlex
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

GROUPS = (
    'none',
    'llm',
    'watch',
    'mic',
    'grafana',
    'share',
)  # capture-group.sh maps each to a setup script
PROVENANCE_COLUMNS = [
    'path',
    'shot_id',
    'pages',
    'source_commit',
    'stack',
    'date',
    'viewport_theme',
    'commit',
    'seed_bundle',
    'utc',
]


@dataclass
class Shot:
    id: str
    file: str
    route: str = '/'
    actions: list[str] = field(default_factory=list)
    theme: str = 'dark'
    crop: str | None = None
    pages: list[str] = field(default_factory=list)
    requires: str = 'none'
    viewport: str = '1280x800'


def load_manifest(path: Path) -> list[Shot]:
    with path.open('rb') as handle:
        entries = tomllib.load(handle).get('shot', [])
    shots = []
    for entry in entries:
        known = {k: v for k, v in entry.items() if k in Shot.__dataclass_fields__}
        shot = Shot(**known)
        if shot.requires not in GROUPS:
            raise ValueError(f'shot {shot.id!r}: unknown requires {shot.requires!r}')
        shots.append(shot)
    return shots


def select(shots: list[Shot], only: set[str], requires: set[str]) -> dict[str, list[Shot]]:
    """Group the chosen shots by requirement, 'none' first, keeping manifest order."""
    unknown = (requires - set(GROUPS)) | (only - {s.id for s in shots})
    if unknown:
        raise ValueError(f'not in the manifest: {", ".join(sorted(unknown))}')
    groups: dict[str, list[Shot]] = {}
    for shot in shots:
        if (only and shot.id not in only) or (requires and shot.requires not in requires):
            continue
        groups.setdefault(shot.requires, []).append(shot)
    return {g: groups[g] for g in GROUPS if g in groups}


def launch_options(requires: str, fresh_name: str, root: Path) -> tuple[list[str], Path | None]:
    """Chromium launch args and Playwright storage state a requirement group's setup wrote.

    The mic group's setup writes mic.env (DOCS_CHROMIUM_ARGS: the fake-media switches); the
    grafana group's writes grafana-state.json. Both live in the fresh stack's state folder.
    A missing file means the setup did not run, which fails visibly.
    """
    state_dir = root / '.claude' / 'tmp' / 'docs-screenshots' / f'otfresh-{fresh_name}'
    if requires == 'mic':
        env_file = state_dir / 'mic.env'
        for line in env_file.read_text(encoding='utf-8').splitlines():
            key, _, value = (shlex.split(line) or [''])[0].partition('=')
            if key == 'DOCS_CHROMIUM_ARGS':
                return shlex.split(value), None
        raise ValueError(f'{env_file} has no DOCS_CHROMIUM_ARGS')
    if requires == 'grafana':
        state = state_dir / 'grafana-state.json'
        if not state.is_file():
            raise FileNotFoundError(f'{state} missing: run the grafana setup first')
        return [], state
    return [], None


def stamp(
    provenance: Path,
    row: dict[str, str],
) -> None:
    """Insert or replace the provenance row for row['path'], keeping the others untouched."""
    rows: list[dict[str, str]] = []
    if provenance.is_file():
        with provenance.open(encoding='utf-8', newline='') as handle:
            rows = list(csv.DictReader(handle, delimiter='\t'))
    merged = {c: row.get(c, '') for c in PROVENANCE_COLUMNS}
    for existing in rows:
        if existing['path'] == merged['path']:
            existing.update(
                {
                    k: v
                    for k, v in merged.items()
                    if v not in ('', '-') or k not in ('shot_id', 'pages')
                }
            )
            break
    else:
        rows.append(merged)
    with provenance.open('w', encoding='utf-8', newline='') as handle:
        writer = csv.DictWriter(
            handle, fieldnames=PROVENANCE_COLUMNS, delimiter='\t', lineterminator='\n'
        )
        writer.writeheader()
        for existing in rows:
            writer.writerow({c: existing.get(c) or '' for c in PROVENANCE_COLUMNS})
