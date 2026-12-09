"""``snapshot`` and ``restore``: identical starting data for every A/B tuning run (plan 7.7).

Postgres: a template database copy (``CREATE DATABASE snap TEMPLATE db``), which is a file-level
copy and fast at any size, but Postgres refuses it while anyone else is connected to the source, so
the backend and workers must be stopped first (``./opentr.sh stop``-style; this tool never kills a
connection). OpenSearch: a snapshot of the chunk indices into a filesystem repository, which needs
``path.repo`` allow-listed (the ``--with-backup`` overlay does it; the same location is used).
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.services.opensearch_snapshot import REPO_LOCATION

REPO = "loadtest_snapshots"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_]{0,30}$")


class SnapshotError(RuntimeError):
    """A snapshot or restore cannot proceed (names, connections, missing snapshot)."""


def check_name(name: str) -> str:
    """Snapshot names double as a database name suffix and a snapshot id: lowercase, digits, ``_``."""
    if not NAME_RE.match(name):
        raise SnapshotError(f"snapshot name must match {NAME_RE.pattern}, got {name!r}")
    return name


def _others_connected(engine: Engine, database: str) -> int:
    with engine.connect() as conn:
        return int(
            conn.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity WHERE datname = :d AND pid <> pg_backend_pid()"
                ),
                {"d": database},
            ).scalar_one()
        )


def _maintenance_engine(engine: Engine) -> Engine:
    from sqlalchemy import create_engine

    return create_engine(engine.url.set(database="postgres"), isolation_level="AUTOCOMMIT")


def pg_snapshot(engine: Engine, name: str) -> str:
    """Copy the current database to ``<db>_snap_<name>``; returns that name."""
    check_name(name)
    db = str(engine.url.database)
    target = f"{db}_snap_{name}"
    if (n := _others_connected(engine, db)) > 0:
        raise SnapshotError(
            f"{n} other sessions are connected to {db}; stop the backend and workers first"
        )
    admin = _maintenance_engine(engine)
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{target}" TEMPLATE "{db}"'))
    admin.dispose()
    return target


def pg_restore(engine: Engine, name: str) -> str:
    """Replace the current database with the snapshot copy; returns the snapshot's database name."""
    check_name(name)
    db = str(engine.url.database)
    source = f"{db}_snap_{name}"
    admin = _maintenance_engine(engine)
    with admin.connect() as conn:
        if (
            conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :d"), {"d": source}
            ).first()
            is None
        ):
            raise SnapshotError(f"no snapshot database {source}")
        busy = conn.execute(
            text("SELECT count(*) FROM pg_stat_activity WHERE datname = :d"), {"d": db}
        ).scalar_one()
        if busy:
            raise SnapshotError(
                f"{busy} sessions are connected to {db}; stop the backend and workers first"
            )
        conn.execute(text(f'DROP DATABASE "{db}"'))
        conn.execute(text(f'CREATE DATABASE "{db}" TEMPLATE "{source}"'))
    admin.dispose()
    return source


def _ensure_repo(client: Any, location: str) -> None:
    client.snapshot.create_repository(
        repository=REPO, body={"type": "fs", "settings": {"location": location}}
    )


def os_snapshot(
    client: Any, name: str, indices: list[str], location: str = REPO_LOCATION
) -> dict[str, Any]:
    """Snapshot ``indices`` (concrete names) into the filesystem repository and wait for it."""
    check_name(name)
    _ensure_repo(client, location)
    resp: dict[str, Any] = client.snapshot.create(
        repository=REPO,
        snapshot=name,
        body={"indices": ",".join(indices), "include_global_state": False},
        params={"wait_for_completion": "true"},
    )
    state = resp.get("snapshot", {}).get("state")
    if state != "SUCCESS":
        raise SnapshotError(f"OpenSearch snapshot {name} ended {state}")
    return resp


def os_restore(client: Any, name: str, location: str = REPO_LOCATION) -> dict[str, Any]:
    """Delete the snapshotted indices from the cluster and restore them from the snapshot."""
    check_name(name)
    _ensure_repo(client, location)
    info = client.snapshot.get(repository=REPO, snapshot=name)["snapshots"][0]
    for index in info["indices"]:
        client.indices.delete(index=index, ignore_unavailable=True)
    resp: dict[str, Any] = client.snapshot.restore(
        repository=REPO,
        snapshot=name,
        body={"indices": ",".join(info["indices"]), "include_global_state": False},
        params={"wait_for_completion": "true"},
    )
    return resp
