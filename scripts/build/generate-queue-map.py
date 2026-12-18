#!/usr/bin/env python3
"""Generate the queue map page, and check that it and the queue wiring are current.

The page ``docs-site/docs/developer-guide/queue-map.md`` says, for every Celery queue: the tasks
routed to it, which worker service consumes it in each compose layout (base, ``--gpu-scale``,
lite, and the home layout of the tiny and small footprints), that worker's pool and concurrency, and the task with the longest time limit. Plans 05 and
14 read the worker split from it.

Sources, all read from the code and never typed here: ``TASK_ROUTES`` and the registered tasks
(``app.core.celery``), ``CeleryQueues`` and the ``-Q`` argument of every worker ``command`` in
``docker-compose.yml`` with the overlays ``deploy/compose/docker-compose.gpu-scale.yml``,
``deploy/compose/docker-compose.lite.yml`` and ``deploy/compose/docker-compose.home.yml`` (whose
written defaults are the ``small`` row of ``deploy/footprints.tsv``).

Usage:
    backend/venv/bin/python scripts/build/generate-queue-map.py           # rewrite the page
    backend/venv/bin/python scripts/build/generate-queue-map.py --check   # fail when it is stale

Exit codes: 0 current, 1 the page is stale or a queue has no (or two) consumers where it must
have exactly one, 2 unusable input.
"""

from __future__ import annotations

import argparse
import difflib
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parents[2]
PAGE = REPO / 'docs-site/docs/developer-guide/queue-map.md'
BASE = REPO / 'docker-compose.yml'
OVERLAYS = {
    'base': None,
    '--gpu-scale': REPO / 'deploy/compose/docker-compose.gpu-scale.yml',
    'lite': REPO / 'deploy/compose/docker-compose.lite.yml',
    'home': REPO / 'deploy/compose/docker-compose.home.yml',
}
#: A queue a layout may leave without a consumer, and why. Lite runs no GPU worker: the tasks
#: that prefer a GPU are rerouted to ``cpu`` by ``gpu_preferred_queue`` (issue #865).
UNSTAFFED = {('lite', 'gpu'): 'lite has no GPU worker; GPU-preferred tasks go to `cpu`'}
_DEFAULT = re.compile(r'\$\{[^}:]*:-((?:[^${}]|\$\{[^}]*\})*)\}')


def _default(text: str) -> str:
    """``${VAR:-x}`` -> ``x`` (the innermost default of a nested one)."""
    while (m := _DEFAULT.search(text)) is not None:
        text = text[: m.start()] + m.group(1) + text[m.end() :]
    return text


def _services(path: Path) -> dict[str, dict[str, Any]]:
    parsed = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
    return {name: dict(svc or {}) for name, svc in (parsed.get('services') or {}).items()}


def _count(svc: dict[str, Any], overlay: dict[str, Any]) -> int:
    """Instances a layout starts: ``scale`` or ``deploy.replicas``; a profile-gated one needs a scale."""
    for source in (overlay, svc):
        replicas = (source.get('deploy') or {}).get('replicas')
        scale = source.get('scale')
        if scale is not None:
            return int(_default(str(scale)))
        if replicas is not None:
            return int(_default(str(replicas)))
    return 0 if svc.get('profiles') else 1


def _command(svc: dict[str, Any]) -> str:
    cmd = svc.get('command')
    return ' '.join(cmd) if isinstance(cmd, list) else str(cmd or '')


def consumers(layout: str) -> dict[str, list[dict[str, str]]]:
    """``queue -> [{service, pool, concurrency}]`` for the running workers of one layout."""
    base = _services(BASE)
    path = OVERLAYS[layout]
    overlay = _services(path) if path else {}
    found: dict[str, list[dict[str, str]]] = {}
    for name, svc in sorted(base.items()):
        over = overlay.get(name, {})
        command = _command(over) if over.get('command') else _command(svc)
        match = re.search(r'-Q\s+([\w,\-]+)', command)
        if not match or _count(svc, over) < 1:
            continue
        pool = re.search(r'--pool=(\S+)', command)
        conc = re.search(r'--concurrency=(\S+)', command)
        row = {
            'service': name,
            'pool': _default(pool.group(1)) if pool else 'prefork',
            'concurrency': _default(conc.group(1)) if conc else 'CPU count',
        }
        for queue in match.group(1).split(','):
            found.setdefault(queue, []).append(row)
    return found


def _app() -> tuple[Any, Any]:
    """Import the app (its settings need a few env vars on a bare host) and return (celery, queues)."""
    tmp = tempfile.gettempdir()
    for key in ('TEMP_DIR', 'DATA_DIR', 'MODELS_DIR'):
        os.environ.setdefault(key, tmp)
    os.environ.setdefault('TESTING', 'True')
    os.chdir(REPO / 'backend')
    sys.path.insert(0, str(REPO / 'backend'))
    from app.core.celery import celery_app
    from app.core.queues import CeleryQueues

    celery_app.loader.import_default_modules()
    return celery_app, CeleryQueues


def tasks_by_queue() -> tuple[dict[str, list[tuple[str, int | None]]], list[str]]:
    """``queue -> [(task, time_limit)]`` from the routes; and the declared queue names."""
    celery_app, queues = _app()
    routes = celery_app.conf.task_routes
    out: dict[str, list[tuple[str, int | None]]] = {q: [] for q in queues.ALL}
    app_default = celery_app.conf.task_time_limit  # what a task without its own limit inherits
    for name, route in sorted(routes.items()):
        task = celery_app.tasks.get(name)
        limit = getattr(task, 'time_limit', None)
        own = limit if limit and limit != app_default else None
        out[route['queue']].append((name, int(own) if own else None))
    return out, list(queues.ALL)


def problems(names: list[str]) -> list[str]:
    """Queues that do not have exactly one consumer service in a layout."""
    bad: list[str] = []
    for layout in OVERLAYS:
        have = consumers(layout)
        for queue in names:
            n = len(have.get(queue, []))
            if n == 1 or (n == 0 and (layout, queue) in UNSTAFFED):
                continue
            bad.append(f'{layout}: queue {queue!r} has {n} consumer service(s)')
    return bad


def render() -> str:
    """The page text."""
    by_queue, names = tasks_by_queue()
    layouts = {layout: consumers(layout) for layout in OVERLAYS}
    lines = [
        '---',
        'title: Queue map',
        '---',
        '',
        '{/*Generated by scripts/build/generate-queue-map.py; do not edit by hand.*/}',
        '',
        'Every Celery queue, the tasks routed to it, and the worker service that consumes it in each',
        'compose layout. Each queue has exactly one consumer service per layout. Generated from',
        '`TASK_ROUTES`, `CeleryQueues` and the `-Q` of each worker in `docker-compose.yml` and its',
        'overlays; the `queue-map-current` hook fails when this page is stale. The home layout is',
        'the one the `tiny` and `small` footprints run (`deploy/footprints.tsv`); its concurrency is',
        'the `small` row, the default written in its overlay.',
        '',
        '| Queue | Tasks | Consumer (base) | Pool, concurrency | Consumer (`--gpu-scale`) | Consumer (lite) | Consumer (home) | Pool, concurrency (home) | Longest own time limit |',
        '|---|---|---|---|---|---|---|---|---|',
    ]
    for queue in names:
        rows = by_queue[queue]
        timed = [(t, s) for t, s in rows if s]
        longest = max(timed, key=lambda r: r[1]) if timed else None
        base_row = (layouts['base'].get(queue) or [{}])[0]
        home_row = (layouts['home'].get(queue) or [{}])[0]

        def who(layout: str, queue: str = queue) -> str:
            got = layouts[layout].get(queue)
            return f'`{got[0]["service"]}`' if got else 'none'

        pool = f'{base_row["pool"]}, {base_row["concurrency"]}' if base_row else '-'
        home_pool = f'{home_row["pool"]}, {home_row["concurrency"]}' if home_row else '-'
        lines.append(
            f'| `{queue}` | {len(rows)} | {who("base")} | {pool} | {who("--gpu-scale")} | '
            f'{who("lite")} | {who("home")} | {home_pool} | '
            f'{f"`{longest[0]}` {longest[1]} s" if longest else "none of its own"} |'
        )
    lines += ['', f'{sum(len(v) for v in by_queue.values())} routed tasks.', '']
    for queue in names:
        rows = by_queue[queue]
        lines += [f'## `{queue}`', '']
        lines += [f'- `{task}`' for task, _ in rows] or ['- (no task is routed here)']
        lines.append('')
    return '\n'.join(lines).rstrip('\n') + '\n'


def main(argv: list[str] | None = None) -> int:
    """Write the page, or with ``--check`` compare it; see the module docstring for exit codes."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--check', action='store_true', help='fail when the page is stale')
    args = parser.parse_args(argv)
    try:
        by_queue, names = tasks_by_queue()
        bad = problems(names)
        text = render()
    except (OSError, ValueError, yaml.YAMLError, ImportError) as exc:
        print(f'queue map: unusable input: {exc}', file=sys.stderr)
        return 2
    if bad:
        print('\n'.join(bad), file=sys.stderr)
        return 1
    if args.check:
        current = PAGE.read_text(encoding='utf-8') if PAGE.exists() else ''
        if current != text:
            diff = difflib.unified_diff(
                current.splitlines(), text.splitlines(), 'page', 'generated', lineterm=''
            )
            print('\n'.join(list(diff)[:60]), file=sys.stderr)
            print('queue-map.md is stale: run scripts/build/generate-queue-map.py', file=sys.stderr)
            return 1
        return 0
    PAGE.write_text(text, encoding='utf-8')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
