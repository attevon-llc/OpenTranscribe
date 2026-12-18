"""``snapshot``/``restore``: Postgres refuses first, and the app engine never joins the source database."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy import event
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from app.scripts.scale_dataset import snapshots as snap
from tests.unit.scripts._scale_snapshot_fakes import FakeAdmin


@pytest.fixture
def engine() -> Any:
    return create_engine("postgresql+psycopg2://u:p@127.0.0.1:1/appdb")


def _admin(monkeypatch: pytest.MonkeyPatch, admin: FakeAdmin) -> FakeAdmin:
    monkeypatch.setattr(snap, "_maintenance_engine", lambda _engine: admin)
    return admin


def test_the_admin_engine_is_unpooled_and_on_the_maintenance_database(engine: Any) -> None:
    admin = snap._maintenance_engine(engine)
    assert isinstance(admin.pool, NullPool)
    assert make_url(str(admin.url.render_as_string(hide_password=False))).database == "postgres"


def test_snapshot_counts_sessions_on_the_admin_connection_and_creates_from_the_template(
    engine: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = _admin(monkeypatch, FakeAdmin(sessions=0))
    assert snap.pg_snapshot(engine, "n1") == "appdb_snap_n1"
    assert admin.statements[-1] == 'CREATE DATABASE "appdb_snap_n1" TEMPLATE "appdb"'
    assert (
        "pid" not in admin.statements[0]
    )  # it is not a pid-excluding count: nobody may be on the source
    assert admin.disposed


def test_snapshot_refuses_while_any_session_is_on_the_source(
    engine: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = _admin(monkeypatch, FakeAdmin(sessions=1))
    with pytest.raises(snap.SnapshotError, match="1 sessions"):
        snap.pg_snapshot(engine, "n1")
    assert not any("CREATE DATABASE" in s for s in admin.statements)
    assert admin.disposed


def test_snapshot_never_opens_a_session_with_the_app_engine(
    engine: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    @event.listens_for(engine, "do_connect")
    def _no_connect(*_args: Any, **_kwargs: Any) -> None:
        pytest.fail("the app engine joined the source database")

    _admin(monkeypatch, FakeAdmin(sessions=0))
    snap.pg_snapshot(engine, "n1")
