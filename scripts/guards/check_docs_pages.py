#!/usr/bin/env python3
"""Docs pages ratchet: published routes keep answering, pages stay short, screen pages show a screen.

Four checks over ``docs-site/docs/`` on one shared baseline (``baselines/docs_pages.txt``):

* ``route::<route>``: a route of ``contracts/docs_routes.txt`` (the snapshot of every route the
  site published before the section regroup) is answered by neither a page nor a ``movedPages``
  redirect in ``docs-site/docusaurus.config.ts``. A redirect whose target page is missing is
  reported as ``redirect::<from>``. Never baseline a route: add the page or the redirect.
* ``long::<page id>``: a hand-written page has more than ``MAX_LINES`` lines (value: its lines).
* ``image::<page id>``: a page in a screen section of ``docs-site/sidebars.ts`` shows no image.
* ``marker::<page id>::<shot id>``: a ``{/*shot: id*/}`` marker is still on a page, waiting for its
  capture. Each capture replaces a marker with the image link, so the baseline shrinks to zero.

* ``orphan::<page id>``: a page is in no sidebar of ``docs-site/sidebars.ts`` and no other page
  links to it, so no reader can reach it. Add it to a sidebar category; never baseline it.

Partials (any path part starting with ``_``) are not pages. Generated pages are exempt by rule:
a page whose first lines say it is generated (``GENERATED``) is not length-checked.

Usage: check_docs_pages.py [--root DIR] [--tighten] [--empty] [--write-baseline --reason TEXT]
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _baseline

HERE = Path(__file__).resolve()
MAX_LINES = 200
#: Sidebar sections whose pages describe a screen, so each must show one.
SCREEN_SECTIONS = frozenset(
    {'Using the app', 'Administration', 'Authentication', 'Models and integrations'}
)
SECTIONS = frozenset(
    {
        'Get started',
        'Using the app',
        'Administration',
        'Authentication',
        'Deploy and operate',
        'Models and integrations',
        'Privacy, legal and compliance',
        'Reference',
        'Developers',
    }
)
DOCS = Path('docs-site') / 'docs'
CONFIG = Path('docs-site') / 'docusaurus.config.ts'
SIDEBARS = Path('docs-site') / 'sidebars.ts'
SNAPSHOT = Path('scripts') / 'guards' / 'contracts' / 'docs_routes.txt'
_GENERATED_HEAD = 4
_FENCE = re.compile(r'^(```|~~~).*?^\1', re.DOTALL | re.MULTILINE)
_MARKER = re.compile(r'\{/\*shot:\s*([A-Za-z0-9_-]+)\s*\*/\}')
_IMAGE = re.compile(
    r'!\[[^\]]*\]\(|<img\b|<Image\b|<ThemedImage\b|\.(?:png|jpe?g|gif|webp|svg)[\'"`)]',
    re.IGNORECASE,
)
_MOVED_BLOCK = re.compile(r'const movedPages[^=]*=\s*\[(.*?)\n\];', re.DOTALL)
_MOVED_ROW = re.compile(r"\[\s*'([^']+)'\s*,\s*'([^']+)'\s*\]")
_LINK_TARGET = re.compile(r'\]\(\s*<?([^)\s>]+)|\b(?:to|href)=["\']([^"\']+)')
_SIDEBAR_TOKEN = re.compile(r"'([^'\n]*)'|\"([^\"\n]*)\"|([\[\]{}])|\blabel\s*:")


def page_ids(root: Path) -> dict[str, Path]:
    """Page id (path under ``docs/`` without extension) -> file, partials left out."""
    docs = root / DOCS
    if not docs.is_dir():
        msg = f'no docs folder at {docs}'
        raise _baseline.ScanError(msg)
    found: dict[str, Path] = {}
    for path in sorted(docs.rglob('*')):
        rel = path.relative_to(docs)
        if path.suffix not in ('.md', '.mdx') or any(p.startswith('_') for p in rel.parts):
            continue
        found[rel.with_suffix('').as_posix()] = path
    return found


def route_of(page_id: str) -> str:
    """The URL path of a page: ``dir/index`` is ``dir``."""
    return page_id[: -len('/index')] if page_id.endswith('/index') else page_id


def moved_pages(root: Path) -> list[tuple[str, str]]:
    """``(from, to)`` rows of ``movedPages`` in the Docusaurus config."""
    text = (root / CONFIG).read_text(encoding='utf-8')
    block = _MOVED_BLOCK.search(text)
    if block is None:
        msg = f'no movedPages list in {CONFIG}'
        raise _baseline.ScanError(msg)
    return _MOVED_ROW.findall(block.group(1))


def snapshot_routes(root: Path) -> list[str]:
    """The routes of the snapshot file, comments left out."""
    lines = (root / SNAPSHOT).read_text(encoding='utf-8').splitlines()
    return [ln.strip() for ln in lines if ln.strip() and not ln.startswith('#')]


def sidebar_sections(text: str) -> dict[str, str]:
    """Doc id -> the nearest enclosing sidebar category named in ``SECTIONS``.

    A small reader of the literal in ``sidebars.ts``: it follows brackets, ``label:`` values and
    the bare strings of an ``items`` array. Whole-line ``//`` comments are dropped first.
    """
    text = re.sub(r'^\s*//.*$', '', text, flags=re.MULTILINE)
    stack: list[dict[str, str]] = []
    want_label = False
    found: dict[str, str] = {}
    for match in _SIDEBAR_TOKEN.finditer(text):
        single, double, bracket = match.groups()
        string = single if single is not None else double
        if bracket in ('[', '{'):
            stack.append({'kind': bracket})
        elif bracket in (']', '}'):
            if stack:
                stack.pop()
        elif string is None:
            want_label = True
        elif want_label:
            want_label = False
            if stack:
                stack[-1]['label'] = string
        elif stack and stack[-1]['kind'] == '[':
            section = next(
                (f['label'] for f in reversed(stack) if f.get('label') in SECTIONS), None
            )
            if section is not None:
                found[string] = section
    return found


def linked_ids(pages: dict[str, Path]) -> set[str]:
    """Page ids that some other page links to (relative or ``/docs/...`` link, no anchor)."""
    found: set[str] = set()
    for pid, path in pages.items():
        base = Path(pid).parent
        for match in _LINK_TARGET.finditer(path.read_text(encoding='utf-8')):
            target = (match.group(1) or match.group(2)).split('#')[0].split('?')[0]
            if not target or '://' in target or target.startswith('mailto:'):
                continue
            if target.startswith('/'):
                resolved = Path(target.removeprefix('/docs').lstrip('/'))
            else:
                resolved = Path(os.path.normpath(base / target))
            stem = resolved.with_suffix('') if resolved.suffix in ('.md', '.mdx') else resolved
            for cand in (stem.as_posix(), (stem / 'index').as_posix()):
                if cand != pid:
                    found.add(cand)
    return found


def has_image(text: str) -> bool:
    """Whether the page shows an image outside code fences."""
    return _IMAGE.search(_FENCE.sub('', text)) is not None


def is_generated(text: str) -> bool:
    """Whether the first lines mark the page as generated."""
    return 'GENERATED' in '\n'.join(text.splitlines()[:_GENERATED_HEAD])


def scan(root: Path) -> dict[str, int]:
    """Every violation as ``key -> value`` (see the module doc for the keys)."""
    pages = page_ids(root)
    routes = {route_of(pid) for pid in pages}
    redirects = dict(moved_pages(root))
    findings: dict[str, int] = {}
    for src, dest in redirects.items():
        if route_of(dest) not in routes:
            findings[f'redirect::{src}'] = 1
    for route in snapshot_routes(root):
        if route not in routes and route not in redirects:
            findings[f'route::{route}'] = 1
    sidebar_text = (root / SIDEBARS).read_text(encoding='utf-8')
    sections = sidebar_sections(sidebar_text)
    in_sidebar = {m.group(1) or m.group(2) for m in _SIDEBAR_TOKEN.finditer(sidebar_text)} - {None}
    linked = linked_ids(pages)
    for pid in pages:
        if pid not in in_sidebar and pid not in linked:
            findings[f'orphan::{pid}'] = 1
    for pid, path in pages.items():
        text = path.read_text(encoding='utf-8')
        lines = text.count('\n') + (1 if text and not text.endswith('\n') else 0)
        if lines > MAX_LINES and not is_generated(text):
            findings[f'long::{pid}'] = lines
        for shot_id in _MARKER.findall(_FENCE.sub('', text)):
            findings[f'marker::{pid}::{shot_id}'] = 1
        if sections.get(pid) in SCREEN_SECTIONS and not has_image(text):
            findings[f'image::{pid}'] = 1
    return findings


def main(argv: list[str] | None = None) -> int:
    """Run the guard; see the module doc."""
    return _baseline.run_scan_guard(
        argv,
        doc=__doc__ or '',
        here=HERE,
        marker='docs-site/docusaurus.config.ts',
        baseline_name='docs_pages.txt',
        scan=scan,
        unit='lines',
        heading=(
            'ERROR: docs pages ratchet failed (a snapshot route must answer, no page is an orphan, a page has at most '
            f'{MAX_LINES} lines, a screen page shows an image).'
        ),
        ok_message=lambda f: f'docs pages ok ({len(f)} baselined)',
    )


if __name__ == '__main__':
    sys.exit(main())
