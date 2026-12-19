#!/usr/bin/env python3
"""Docs name only links, settings and routes that exist (ratchet, baselined).

Ported from the shared standards kit (``engineering-standards/templates/guards/
check_docs_vs_code.py``, standard 05-docs-vs-code), with this repo's baseline module in place of
the kit's. Over every tracked ``*.md`` and ``*.mdx`` file outside fenced code blocks:

* a relative link or image target must resolve to a tracked file or directory (anchors are not
  checked);
* a backticked ALL_CAPS name that starts with a prefix in ``guards.toml`` ``env_prefixes`` must
  be read by some tracked non-Markdown file, other than an env template that only advertises it
  (a settings class, a compose file, a script, engine code);
* a backticked route that starts with a ``route_prefixes`` entry, such as ``GET /api/files/{id}``,
  must be a path of the OpenAPI snapshot (``openapi`` in ``guards.toml``) or the start of one
  (``/api/admin`` names a group of routes);
* a ``localhost:N`` or ``127.0.0.1:N`` within 40 characters of a compose service name must be a
  host port that service publishes (``port``, from the ``ports:`` of ``docker-compose.yml`` and
  the overlays of ``deploy/compose/overlays.tsv``). A ``service:port`` pair, a path segment and
  the word ``docs`` outside backticks are not service names. In a table row only the cell that
  holds the address is searched.

Plans and history (``design/``, ``plans/``, ``research/``, ``releases/``, ``CHANGELOG.md``) may
name settings and routes they will add; their links are still checked.

Findings are keyed ``<doc>::<kind>::<name>`` in ``baselines/docs_vs_code.txt``; the baseline
only shrinks (DOC-1a, DOC-1b, then DOC-3a to DOC-3c empty it). Unreadable input exits 2.

Usage:
    check_docs_vs_code.py [--root DIR] [--baseline FILE] [--config FILE] [--tighten] [--empty]
    check_docs_vs_code.py --write-baseline --reason TEXT [--force]
"""

from __future__ import annotations

import fnmatch
import json
import posixpath
import re
import subprocess
import sys
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _baseline as bl

_HERE = Path(__file__).resolve().parent
LINK = re.compile(r'!?\[[^\]]*\]\(([^)\s]+)(?:\s+"[^"]*")?\)')
FENCE = re.compile(r'^(```|~~~)')
PLANS = re.compile(r'(^|/)(design|plans?|research|releases?)/|(^|/)CHANGELOG\.md$')
ROUTE = re.compile(r'`(?:(?:GET|POST|PUT|PATCH|DELETE)\s+)?(/[A-Za-z0-9_\-./{}]*)`')
NAME = re.compile(r'\b[A-Z][A-Z0-9_]*[A-Z0-9]\b')
DOC_SUFFIXES = ('.md', '.mdx')
# A docs-site link names a page without its extension (Docusaurus resolves it).
PAGE_SUFFIXES = ('.md', '.mdx', '/index.md', '/index.mdx', '/README.md')
PORT_REF = re.compile(r'(?:localhost|127\.0\.0\.1):(\d{2,5})\b')
_PORT_WINDOW = 40
_SERVICE_HEADER = re.compile(r'^  ([a-z][a-z0-9-]*):\s*$')
_PORT_ENTRY = re.compile(
    r'^\s+-\s+["\']?(?:\$\{[A-Z_]+:-[0-9.]+\}:|[0-9.]+:)?(?:\$\{[A-Z0-9_]+:-(\d+)\}|(\d+)):\d+["\']?\s*(?:#.*)?$'
)
# Words that are also ordinary prose count as a service only inside backticks.
_AMBIGUOUS_SERVICES = frozenset({'docs'})
# Inline code spans that are not prose claims: a link is parsed outside them only.
_CODE_SPAN = re.compile(r'`[^`]*`')


def doc_lines(text: str) -> Iterator[tuple[int, str, bool]]:
    """Yield ``(line number, line, inside a fenced block)`` for each line of ``text``."""
    fenced = False
    for n, line in enumerate(text.splitlines(), start=1):
        if FENCE.match(line.strip()):
            fenced = not fenced
            continue
        yield n, line, fenced


def _norm(route: str) -> str:
    return re.sub(r'\{[^}]*\}', '{}', route.rstrip('/') or '/')


def openapi_paths(path: Path) -> set[str]:
    """Normalised paths of an OpenAPI JSON file; ``ScanError`` when it is unusable."""
    try:
        spec = json.loads(path.read_text(encoding='utf-8'))
        paths = spec['paths']
    except (OSError, ValueError, KeyError, TypeError) as exc:
        msg = f'{path} is not a usable OpenAPI file: {exc}'
        raise bl.ScanError(msg) from exc
    if not isinstance(paths, dict) or not paths:
        msg = f'{path} has no paths'
        raise bl.ScanError(msg)
    return {_norm(p) for p in paths}


def route_exists(route: str, known: set[str]) -> bool:
    """True when ``route`` is a path of the contract or the start of one (segment boundary)."""
    wanted = _norm(route)
    return wanted in known or any(p.startswith(wanted + '/') for p in known)


def _tracked(root: Path) -> list[str]:
    try:
        out = subprocess.run(
            ['git', 'ls-files', '-z'], cwd=root, capture_output=True, check=True, timeout=60
        ).stdout.decode('utf-8', 'surrogateescape')
    except (OSError, subprocess.SubprocessError) as exc:
        msg = f'git ls-files did not run: {exc}'
        raise bl.ScanError(msg) from exc
    return [f for f in out.split('\0') if f and (root / f).is_file()]


def _vendored(root: Path, files: list[str]) -> set[str]:
    """Documents a tracked ``MANIFEST.json`` pins by hash: copied verbatim, not ours to fix.

    A manifest is ``{"files": {<name>: {...}}}`` and names files beside itself. One that does not
    have that shape vendors nothing.
    """
    out: set[str] = set()
    for rel in files:
        if posixpath.basename(rel) != 'MANIFEST.json':
            continue
        text = _read(root, rel)
        try:
            names = json.loads(text or '')['files']
        except (ValueError, KeyError, TypeError):
            continue
        if isinstance(names, dict):
            out.update(posixpath.join(posixpath.dirname(rel), str(n)) for n in names)
    return out


def _read(root: Path, rel: str) -> str | None:
    try:
        return (root / rel).read_text(encoding='utf-8')
    except (UnicodeDecodeError, OSError):
        return None


@dataclass(frozen=True)
class Config:
    """The ``[docs_vs_code]`` table of ``guards.toml``."""

    env_prefixes: tuple[str, ...]
    route_prefixes: tuple[str, ...]
    route_extra: tuple[str, ...]
    env_template_globs: tuple[str, ...]
    openapi: str


def load_config(path: Path) -> Config:
    """Read ``[docs_vs_code]``; ``ScanError`` when it is missing or has the wrong shape."""
    try:
        table = tomllib.loads(path.read_text(encoding='utf-8'))['docs_vs_code']
        lists = {
            k: tuple(table[k])
            for k in ('env_prefixes', 'route_prefixes', 'route_extra', 'env_template_globs')
        }
        openapi = table['openapi']
    except (OSError, ValueError, KeyError, TypeError) as exc:
        msg = f'{path} has no usable [docs_vs_code] table: {exc}'
        raise bl.ScanError(msg) from exc
    if not isinstance(openapi, str) or not all(
        isinstance(v, str) for values in lists.values() for v in values
    ):
        msg = f'{path}: [docs_vs_code] holds a value of the wrong type'
        raise bl.ScanError(msg)
    return Config(openapi=openapi, **lists)


def _code_names(root: Path, files: list[str], templates: tuple[str, ...]) -> set[str]:
    """Every ALL_CAPS token in a tracked non-Markdown file that actually reads settings."""
    names: set[str] = set()
    for rel in files:
        base = posixpath.basename(rel)
        if rel.endswith(DOC_SUFFIXES) or rel.startswith('scripts/guards/'):
            continue
        if any(fnmatch.fnmatch(base, g) for g in templates):
            continue
        if (text := _read(root, rel)) is not None:
            names.update(NAME.findall(text))
    return names


def service_ports(root: Path, files: set[str]) -> dict[str, set[int]]:
    """``{service: host ports it publishes}`` from the compose files named in ``overlays.tsv``."""
    names = ['docker-compose.yml']
    if (table := _read(root, 'deploy/compose/overlays.tsv')) is not None:
        names += [ln.split('\t')[1] for ln in table.splitlines()[1:] if ln.count('\t') >= 1]
    found: dict[str, set[int]] = {}
    for rel in (n for n in names if n in files):
        in_services, service = False, ''
        for line in (_read(root, rel) or '').splitlines():
            if line and not line[0].isspace() and not line.startswith('#'):
                in_services = line.startswith('services:')
            elif in_services and (header := _SERVICE_HEADER.match(line)):
                service = header[1]
            elif in_services and service and (entry := _PORT_ENTRY.match(line)):
                found.setdefault(service, set()).add(int(entry[1] or entry[2]))
    return found


def _wrong_ports(line: str, ports: dict[str, set[int]]) -> Iterator[tuple[int, str]]:
    """``(port, services)`` for each address in ``line`` that no named service publishes."""
    for ref in PORT_REF.finditer(line):
        window = line[max(0, ref.start() - _PORT_WINDOW) : ref.end() + _PORT_WINDOW]
        if line.lstrip().startswith('|'):
            # A table row's cells are separate facts: a "read by: backend" column names no
            # service the address in another cell belongs to.
            start = line.rfind('|', 0, ref.start()) + 1
            end = line.find('|', ref.end())
            window = line[start : end if end != -1 else len(line)]
        named = [
            svc
            for svc in ports
            if re.search(
                (r'`' + re.escape(svc) + r'`')
                if svc in _AMBIGUOUS_SERVICES
                else r'(?<![\w/.-])' + re.escape(svc) + r'(?![\w/.:-])',
                window,
            )
        ]
        port = int(ref[1])
        if named and not any(port in ports[svc] for svc in named):
            yield port, '+'.join(sorted(named))


def scan(root: Path, config_path: Path) -> dict[str, int]:
    """Findings keyed ``<doc>::<kind>::<name>`` (value 1) for every tracked doc."""
    cfg = load_config(config_path)
    files = _tracked(root)
    if not files:
        msg = 'no tracked files found; wrong --root?'
        raise bl.ScanError(msg)
    tracked_set = set(files)
    dirs = {p for f in files for p in map(str, Path(f).parents)}
    known_routes = openapi_paths(root / cfg.openapi) | {_norm(r) for r in cfg.route_extra}
    code = _code_names(root, files, cfg.env_template_globs)
    ports = service_ports(root, tracked_set)
    vendored = _vendored(root, files)
    found: dict[str, int] = {}
    for rel in (f for f in files if f.endswith(DOC_SUFFIXES) and f not in vendored):
        text = _read(root, rel)
        if text is None:
            msg = f'{rel} cannot be read'
            raise bl.ScanError(msg)
        plan = bool(PLANS.search(rel))
        for _n, line, fenced in doc_lines(text):
            if fenced:
                continue
            for raw_target in LINK.findall(_CODE_SPAN.sub('', line)):
                target = raw_target.split('#')[0]
                if not target or re.match(r'^[a-z][a-z0-9+.-]*:', target) or target.startswith('/'):
                    continue
                resolved = posixpath.normpath(posixpath.join(posixpath.dirname(rel), target))
                if not any(
                    c in tracked_set or c.rstrip('/') in dirs
                    for c in (resolved, *(resolved + ext for ext in PAGE_SUFFIXES))
                ):
                    found[f'{rel}::link::{target}'] = 1
            if plan:
                continue
            for span in re.findall(r'`([^`]*)`', line):
                if span.startswith(cfg.env_prefixes) and NAME.fullmatch(span) and span not in code:
                    found[f'{rel}::setting::{span}'] = 1
            for port, services in _wrong_ports(line, ports):
                found[f'{rel}::port::{port}@{services}'] = 1
            for route in ROUTE.findall(line):
                if (
                    route.startswith(cfg.route_prefixes)
                    and '...' not in route
                    and not route_exists(route, known_routes)
                ):
                    found[f'{rel}::route::{route}'] = 1
    return found


def main(argv: list[str] | None = None) -> int:
    """Run the guard and return the process exit code (0 ok, 1 findings, 2 unusable input)."""
    return bl.run_scan_guard(
        argv,
        doc=__doc__ or '',
        here=_HERE,
        marker='opentr.sh',
        baseline_name='docs_vs_code.txt',
        scan=lambda root: scan(root, root / 'scripts' / 'guards' / 'guards.toml'),
        unit='doc finding(s)',
        heading='docs name something the code does not have:',
        ok_message=lambda f: f'docs-vs-code ratchet ok: {len(f)} baselined finding(s)',
    )


if __name__ == '__main__':
    sys.exit(main())
