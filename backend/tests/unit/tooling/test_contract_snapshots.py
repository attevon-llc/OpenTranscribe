"""Three wire contracts of the backend are equal to their committed snapshots.

A module move must change no Celery task name or queue, no HTTP route and no beat schedule
key (docs/design/repo-hardening/06-backend-code-structure.md, BE-6). Each of the three is read
from the running objects and compared with a file in ``contract_snapshots/``:

* ``tasks.txt``: every registered task of this codebase and the queue ``TASK_ROUTES`` gives it;
* ``routes.txt``: every (method, path, endpoint name) of the API in registration order, since
  the first matching route wins;
* ``beat.txt``: every beat schedule key and the task it names.

A deliberate change is recorded with ``UPDATE_CONTRACT_SNAPSHOTS=1`` and reviewed as a diff.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from starlette.routing import Mount
from starlette.routing import Route
from starlette.routing import WebSocketRoute

from app.core.celery import celery_app
from app.core.celery_beat import BEAT_SCHEDULE
from app.core.celery_routing import TASK_ROUTES
from app.main import app

SNAPSHOTS = Path(__file__).parent / "contract_snapshots"
UNROUTED = "-"


def task_table() -> list[str]:
    """``name<TAB>queue`` per registered task of this codebase, sorted by name."""
    celery_app.loader.import_default_modules()  # register every module in `include=`
    names = [
        name
        for name, task in celery_app.tasks.items()
        if not name.startswith("celery.") and getattr(task, "__module__", "").startswith("app.")
    ]
    # Celery derives a missing `name=` from the module path, which a move would then change.
    derived = [name for name in names if name.startswith("app.")]
    assert derived == [], f"tasks without an explicit name=: {derived}"
    return sorted(f"{name}\t{TASK_ROUTES.get(name, {}).get('queue', UNROUTED)}" for name in names)


def route_table() -> list[str]:
    """``METHOD<TAB>path<TAB>endpoint name`` per route and method, in registration order."""
    rows: list[str] = []
    for route in app.router.routes:
        assert isinstance(route, Route | WebSocketRoute | Mount), f"unknown route kind: {route!r}"
        # WebSocketRoute and Mount have no `methods`; they still occupy a place in the order.
        http_methods = route.methods if isinstance(route, Route) else None
        methods = sorted(http_methods or [type(route).__name__])
        rows.extend(f"{method}\t{route.path}\t{route.name}" for method in methods)
    return rows


def beat_table() -> list[str]:
    """``schedule key<TAB>task name`` per beat entry, sorted by key."""
    return sorted(f"{key}\t{entry['task']}" for key, entry in BEAT_SCHEDULE.items())


TABLES = {"tasks.txt": task_table, "routes.txt": route_table, "beat.txt": beat_table}
MINIMUM_ROWS = {"tasks.txt": 90, "routes.txt": 600, "beat.txt": 10}


@pytest.mark.parametrize("filename", sorted(TABLES))
def test_contract_equals_its_snapshot(filename: str) -> None:
    current = TABLES[filename]()
    snapshot = SNAPSHOTS / filename
    if os.environ.get("UPDATE_CONTRACT_SNAPSHOTS") == "1":
        snapshot.write_text("\n".join(current) + "\n", encoding="utf-8")
    recorded = snapshot.read_text(encoding="utf-8").splitlines()

    # A half-imported app would make an equal-to-snapshot check pass on a short table.
    assert len(current) >= MINIMUM_ROWS[filename], f"only {len(current)} rows in {filename}"
    assert current == recorded, (
        f"{filename} changed. A move must not change it; a deliberate change is recorded with "
        "UPDATE_CONTRACT_SNAPSHOTS=1 and reviewed as a diff."
    )
