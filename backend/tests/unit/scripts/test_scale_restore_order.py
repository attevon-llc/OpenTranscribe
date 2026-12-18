"""``restore`` checks Postgres first, so a refused restore changes nothing in OpenSearch."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import create_engine

from app.scripts.scale_dataset import cli
from app.scripts.scale_dataset import snapshots as snap
from tests.unit.scripts._scale_snapshot_fakes import FakeAdmin
from tests.unit.scripts._scale_snapshot_fakes import FakeOpenSearch


@pytest.fixture
def engine() -> Any:
    return create_engine("postgresql+psycopg2://u:p@127.0.0.1:1/appdb")


def _admin(monkeypatch: pytest.MonkeyPatch, admin: FakeAdmin) -> FakeAdmin:
    monkeypatch.setattr(snap, "_maintenance_engine", lambda _engine: admin)
    return admin


def test_a_refused_postgres_restore_leaves_opensearch_untouched(
    engine: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _admin(monkeypatch, FakeAdmin(sessions=2))
    client = FakeOpenSearch()
    monkeypatch.setattr(cli, "_stack", lambda: (engine, client))
    monkeypatch.setattr(cli, "require_isolated_target", lambda *_a, **_k: "fresh:x")
    with pytest.raises(snap.SnapshotError, match="2 sessions"):
        cli.main(["restore", "--fresh", "x", "--name", "n1"])
    assert client.calls == []


def test_a_missing_snapshot_database_also_refuses_before_opensearch(
    engine: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _admin(monkeypatch, FakeAdmin(sessions=0, snapshot_exists=False))
    client = FakeOpenSearch()
    monkeypatch.setattr(cli, "_stack", lambda: (engine, client))
    monkeypatch.setattr(cli, "require_isolated_target", lambda *_a, **_k: "fresh:x")
    with pytest.raises(snap.SnapshotError, match="no snapshot database"):
        cli.main(["restore", "--fresh", "x", "--name", "n1"])
    assert client.calls == []


def test_an_allowed_restore_swaps_both_stores(engine: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    admin = _admin(monkeypatch, FakeAdmin(sessions=0))
    client = FakeOpenSearch()
    monkeypatch.setattr(cli, "_stack", lambda: (engine, client))
    monkeypatch.setattr(cli, "require_isolated_target", lambda *_a, **_k: "fresh:x")
    assert cli.main(["restore", "--fresh", "x", "--name", "n1"]) == 0
    assert "indices.delete" in client.calls and "snapshot.restore" in client.calls
    assert any(s.startswith('DROP DATABASE "appdb"') for s in admin.statements)
