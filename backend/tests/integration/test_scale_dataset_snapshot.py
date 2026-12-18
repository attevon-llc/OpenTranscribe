"""``snapshot`` and ``restore`` against a real Postgres (needs ``run-backend-tests.sh --throwaway-db``).

The source is a database of its own, created here, so the test process's other sessions (the
suite's engines on the main database) cannot make the "no other session" precondition fail.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.pool import NullPool

from app.scripts.scale_dataset import snapshots as snap

pytestmark = pytest.mark.integration


def _admin() -> Engine:
    from app.db.base import engine as app_engine

    return create_engine(
        app_engine.url.set(database="postgres"), isolation_level="AUTOCOMMIT", poolclass=NullPool
    )


def _wait_until_unconnected(admin: Engine, database: str) -> None:
    """A closed client's backend can stay in pg_stat_activity for a few ms; bound the wait."""
    deadline = time.monotonic() + 10
    with admin.connect() as conn:
        while time.monotonic() < deadline:
            query = text("SELECT count(*) FROM pg_stat_activity WHERE datname = :d")
            if conn.execute(query, {"d": database}).scalar_one() == 0:
                return
            time.sleep(0.05)
        rows = conn.execute(
            text(
                "SELECT pid, backend_type, state, application_name FROM pg_stat_activity WHERE datname = :d"
            ),
            {"d": database},
        ).all()
    pytest.fail(f"sessions never left {database}: {rows}")


@pytest.fixture
def source() -> Iterator[Engine]:
    """A fresh database holding one table; yields a POOLED engine on it that has not connected yet."""
    name = f"snapt_{uuid.uuid4().hex[:8]}"
    admin = _admin()
    # The suite's DDL-lock hook (tests/fixtures/db_locks.py) opens a holder session on whichever database a
    # test first touches in a transaction, and keeps it to teardown. Touch `postgres` first so the
    # holder lands there and not on the database this test snapshots.
    primer = create_engine(admin.url, poolclass=NullPool)
    with primer.connect() as conn:
        conn.execute(text("SELECT 1"))
    primer.dispose()
    try:
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{name}"'))
        setup = create_engine(admin.url.set(database=name), poolclass=NullPool)
        with setup.begin() as conn:
            conn.execute(text("CREATE TABLE t (n int)"))
            conn.execute(text("INSERT INTO t VALUES (1)"))
        setup.dispose()
        _wait_until_unconnected(admin, name)
        app_like = create_engine(admin.url.set(database=name), pool_size=2)
        try:
            yield app_like
        finally:
            app_like.dispose()
    finally:
        with admin.connect() as conn:
            for db in (f"{name}_snap_a", f"{name}_snap_b", name):
                conn.execute(text(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)'))
        admin.dispose()


def _rows(engine: Engine) -> list[int]:
    with engine.connect() as conn:
        return [r[0] for r in conn.execute(text("SELECT n FROM t ORDER BY n"))]


def test_snapshot_then_restore_round_trips_the_data(source: Engine) -> None:
    created = snap.pg_snapshot(source, "a")
    assert created == f"{source.url.database}_snap_a"

    with source.begin() as conn:  # the app engine joins only now, as the backend would later
        conn.execute(text("INSERT INTO t VALUES (2)"))
    assert _rows(source) == [1, 2]
    source.dispose()
    _wait_until_unconnected(_admin(), str(source.url.database))

    snap.pg_restore_check(source, "a")
    snap.pg_restore(source, "a")
    assert _rows(source) == [1]


def test_a_connected_session_refuses_snapshot_and_restore_and_changes_nothing(
    source: Engine,
) -> None:
    snap.pg_snapshot(source, "b")
    with source.connect():  # stays on the source: a backend left running
        with pytest.raises(snap.SnapshotError, match="sessions are connected"):
            snap.pg_snapshot(source, "a")
        with pytest.raises(snap.SnapshotError, match="sessions are connected"):
            snap.pg_restore_check(source, "b")
        with pytest.raises(snap.SnapshotError, match="sessions are connected"):
            snap.pg_restore(source, "b")
        assert _rows(source) == [1]
