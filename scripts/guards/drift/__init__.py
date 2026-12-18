"""Shared readers for the fact-drift tests (XL-4): compose files, shell arrays, fixture copies.

A fact written in several places has one source; each drift test compares the copies with it.
Every reader takes a ``root`` so a test can run the same check on a copy of the tree with one
planted difference (the red half of red-then-green) instead of on the live tree.

``KNOWN_DRIFT`` pattern: a test lists the findings that exist today, keyed by id with the lane
that fixes them, and asserts the live findings equal that table. A new finding fails the test; a
fixed one makes its entry stale and fails it too, so the table can only shrink (XL-5 asserts it
empty). ``assert_known_drift`` is the one place that rule is written.
"""

from __future__ import annotations

import csv
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import yaml

__all__ = [
    'assert_known_drift',
    'compose_files',
    'compose_services',
    'copy_files',
    'plant',
    'published_ports',
    'read',
    'shell_array',
]

BASE_COMPOSE = 'docker-compose.yml'
OVERLAY_TABLE = 'deploy/compose/overlays.tsv'


def read(root: Path, rel: str) -> str:
    """Text of ``rel`` under ``root``."""
    return (root / rel).read_text(encoding='utf-8')


def compose_files(root: Path) -> list[str]:
    """The base compose file then every overlay of ``overlays.tsv``, as repo-relative paths."""
    with (root / OVERLAY_TABLE).open(encoding='utf-8', newline='') as handle:
        rows = list(csv.DictReader(handle, delimiter='\t'))
    return [BASE_COMPOSE, *(row['file'] for row in rows)]


def compose_services(root: Path) -> dict[str, dict[str, dict[str, Any]]]:
    """``{compose file: {service name: service mapping}}`` for every compose file."""
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for rel in compose_files(root):
        doc = yaml.safe_load(read(root, rel)) or {}
        out[rel] = {name: (svc or {}) for name, svc in (doc.get('services') or {}).items()}
    return out


PORT_MAPPING = re.compile(r'\$\{(?P<var>[A-Z0-9_]+):-(?P<default>\d+)\}:(?P<container>\d+)$')


def published_ports(root: Path) -> list[tuple[str, str, str, int, int]]:
    """``(file, service, var, default host port, container port)`` for each variable mapping."""
    return [
        (rel, name, match['var'], int(match['default']), int(match['container']))
        for rel, services in compose_services(root).items()
        for name, svc in services.items()
        for entry in svc.get('ports') or []
        if (match := PORT_MAPPING.search(str(entry)))
    ]


def shell_array(text: str, name: str) -> list[str]:
    """The quoted or bare words of ``NAME=( ... )`` in shell ``text`` (comments dropped)."""
    words: list[str] = []
    inside = False
    for raw in text.splitlines():
        line = raw.split('#', 1)[0]
        if not inside:
            if not line.startswith(f'{name}=('):
                continue
            line = line[len(name) + 2 :]
            inside = True
        words += [w.strip('"\'') for w in line.split(')')[0].split()]
        if ')' in line:
            return words
    msg = f'shell array {name} is not closed' if inside else f'no shell array {name}'
    raise KeyError(msg)


def copy_files(root: Path, dest: Path, rels: list[str]) -> Path:
    """Copy ``rels`` from ``root`` into ``dest`` (same relative paths) and return ``dest``."""
    for rel in rels:
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / rel, target)
    return dest


def plant(root: Path, rel: str, old: str, new: str) -> None:
    """Replace ``old`` by ``new`` in ``root/rel``; fail loudly when ``old`` is not there."""
    text = read(root, rel)
    assert old in text, f'{rel} does not contain {old!r}; the planted difference would be a no-op'
    (root / rel).write_text(text.replace(old, new), encoding='utf-8')


def assert_known_drift(found: dict[str, str], known: dict[str, str]) -> None:
    """Fail on a finding not in ``known`` and on an entry of ``known`` that no longer happens."""
    new = {key: msg for key, msg in found.items() if key not in known}
    stale = sorted(key for key in known if key not in found)
    assert not new, 'new drift: ' + '; '.join(f'{k}: {m}' for k, m in new.items())
    assert not stale, f'fixed, remove from KNOWN_DRIFT: {stale}'


def tracked_files(root: Path, suffixes: tuple[str, ...], skip: tuple[str, ...] = ()) -> list[str]:
    """Tracked files under ``root`` with a suffix of ``suffixes`` and no prefix of ``skip``.

    A copy of the tree made for a planted difference has no ``.git``; its files are walked.
    """
    if (root / '.git').exists():
        listing = subprocess.run(
            ['git', 'ls-files'], cwd=root, capture_output=True, text=True, check=True
        ).stdout.splitlines()
    else:
        listing = [str(p.relative_to(root)) for p in root.rglob('*') if p.is_file()]
    return [
        rel
        for rel in listing
        if rel.endswith(suffixes) and not rel.startswith(skip) and (root / rel).is_file()
    ]
