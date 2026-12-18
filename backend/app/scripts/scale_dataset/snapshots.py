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

from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.engine import Engine
from sqlalchemy.pool import NullPool

from app.services.backup.opensearch_snapshot import REPO_LOCATION

REPO = "loadtest_snapshots"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_]{0,30}$")


class SnapshotError(RuntimeError):
    """A snapshot or restore cannot proceed (names, connections, missing snapshot)."""


def check_name(name: str) -> str:
    """Snapshot names double as a database name suffix and a snapshot id: lowercase, digits, ``_``."""
    if not NAME_RE.match(name):
        raise SnapshotError(f"snapshot name must match {NAME_RE.pattern}, got {name!r}")
    return name


def _maintenance_engine(engine: Engine) -> Engine:
    """A dedicated, non-pooled admin engine on the ``postgres`` maintenance database.

    ``CREATE DATABASE ... TEMPLATE`` needs the source database to have no other session (PostgreSQL
    docs, "Template Databases"), so nothing here may open one on it: not even a pooled connection
    that is merely idle. Every check and statement goes through this engine instead.
    """
    return create_engine(
        engine.url.set(database="postgres"), isolation_level="AUTOCOMMIT", poolclass=NullPool
    )


def _sessions(conn: Connection, database: str) -> int:
    return int(
        conn.execute(
            text("SELECT count(*) FROM pg_stat_activity WHERE datname = :d"), {"d": database}
        ).scalar_one()
    )


def _require_quiet(conn: Connection, database: str) -> None:
    if n := _sessions(conn, database):
        raise SnapshotError(
            f"{n} sessions are connected to {database}; stop the backend and workers first"
        )


def pg_snapshot(engine: Engine, name: str) -> str:
    """Copy the current database to ``<db>_snap_<name>``; returns that name."""
    check_name(name)
    db = str(engine.url.database)
    target = f"{db}_snap_{name}"
    admin = _maintenance_engine(engine)
    try:
        with admin.connect() as conn:
            _require_quiet(conn, db)
            conn.execute(text(f'CREATE DATABASE "{target}" TEMPLATE "{db}"'))
    finally:
        admin.dispose()
    return target


def pg_restore_check(engine: Engine, name: str) -> str:
    """Refuse unless Postgres can restore ``name`` now; changes nothing. Returns the snapshot database.

    The caller runs this before replacing the OpenSearch indices, so a refused restore (live
    sessions, missing snapshot) leaves both stores as they were.
    """
    check_name(name)
    db = str(engine.url.database)
    source = f"{db}_snap_{name}"
    admin = _maintenance_engine(engine)
    try:
        with admin.connect() as conn:
            _check_restorable(conn, db, source)
    finally:
        admin.dispose()
    return source


def _check_restorable(conn: Connection, db: str, source: str) -> None:
    exists = conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :d"), {"d": source})
    if exists.first() is None:
        raise SnapshotError(f"no snapshot database {source}")
    _require_quiet(conn, db)


def pg_restore(engine: Engine, name: str) -> str:
    """Replace the current database with the snapshot copy; returns the snapshot's database name.

    Refuses, before anything changes, when the snapshot is missing or any session is connected;
    run :func:`pg_restore_check` first when something else must change only if this will succeed.
    """
    check_name(name)
    db = str(engine.url.database)
    source = f"{db}_snap_{name}"
    admin = _maintenance_engine(engine)
    try:
        with admin.connect() as conn:
            _check_restorable(conn, db, source)
            conn.execute(text(f'DROP DATABASE "{db}"'))
            conn.execute(text(f'CREATE DATABASE "{db}" TEMPLATE "{source}"'))
    finally:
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
