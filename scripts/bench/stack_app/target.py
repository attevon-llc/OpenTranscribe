"""Which stack a run talks to: resolved through compose labels, overridable by argument or env."""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent.parent.parent
ENGINE_HTTP_PORT = 8710


@dataclass(frozen=True)
class AppTarget:
    """One stack: backend API, UI (the live WebSocket proxy), two containers, compose project if known."""

    api_url: str
    ui_url: str
    engine_container: str
    postgres_container: str
    project: str = ''


def add_target_args(ap: argparse.ArgumentParser) -> None:
    """The stack selection flags every subcommand takes (environment names in the help)."""
    env = os.environ.get
    group = ap.add_argument_group('stack (one of --fresh/--project, or the four overrides)')
    group.add_argument('--fresh', default=env('OT_APP_FRESH'), help='`opentr.sh --fresh` name')
    group.add_argument('--project', default=env('OT_APP_PROJECT'), help='compose project name')
    group.add_argument(
        '--api-url', default=env('OT_APP_API_URL'), help='backend, e.g. http://localhost:5174'
    )
    group.add_argument(
        '--ui-url',
        default=env('OT_APP_UI_URL'),
        help='UI (proxies /engine), e.g. http://localhost:5173',
    )
    group.add_argument('--engine-container', default=env('OT_APP_ENGINE_CONTAINER'))
    group.add_argument('--postgres-container', default=env('OT_APP_POSTGRES_CONTAINER'))


def from_stack(ports: dict[str, int], engine: str, postgres: str) -> AppTarget:
    """Build the target from the ports a resolved stack publishes (never offset arithmetic)."""
    missing = [v for v in ('BACKEND_PORT', 'FRONTEND_PORT') if v not in ports]
    if missing or not engine or not postgres:
        raise SystemExit(
            f'stack is missing {missing or ""} engine={engine!r} postgres={postgres!r}; '
            'is it up (./opentr.sh status)? or pass the overrides'
        )
    return AppTarget(
        f'http://localhost:{ports["BACKEND_PORT"]}',
        f'http://localhost:{ports["FRONTEND_PORT"]}',
        engine,
        postgres,
    )


def resolve_target(args: argparse.Namespace) -> AppTarget:
    """The explicit overrides when all four are given, else the stack `--fresh`/`--project` names."""
    explicit = (args.api_url, args.ui_url, args.engine_container, args.postgres_container)
    if all(explicit):
        return AppTarget(*explicit, project=args.project or '')
    if not (args.fresh or args.project):
        raise SystemExit('name the stack: --fresh NAME or --project P (or give all four overrides)')
    sys.path.insert(0, str(HERE / 'lib'))
    import stack_target

    try:
        stack: Any = stack_target.resolve(
            stack_target.REPO_ROOT, fresh=args.fresh, project=args.project
        )
    except stack_target.StackError as exc:
        raise SystemExit(exc.line()) from exc
    found = from_stack(stack.ports, stack.first('ot-engine'), stack.first('postgres'))
    return AppTarget(
        args.api_url or found.api_url,
        args.ui_url or found.ui_url,
        args.engine_container or found.engine_container,
        args.postgres_container or found.postgres_container,
        stack.project,
    )
