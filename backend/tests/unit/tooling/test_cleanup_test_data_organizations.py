"""The cleanup sweep's organization plane.

One committed ``organization`` row flips a ``TENANCY_MODE=auto`` deployment to multi-tenant,
which turned 135 single-tenant admin tests red when two ``e2e-delres-*`` organizations were
left behind by a killed run: the sweep removed those runs' collections and tags but had no
organization plane. An organization has no API delete route, so it is deleted by SQL, behind
the same execute guard, after every referencing row is gone.

Unit-only: fake connections that answer exactly the statements the plane issues.
"""

from __future__ import annotations

import importlib.util
import sys
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from sqlalchemy.exc import IntegrityError

_REPO = Path(__file__).resolve().parents[4]


def _load(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cleanup = _load(
    "cleanup_test_data_organizations", _REPO / "scripts" / "dev" / "cleanup-test-data.py"
)

UUID_A = "11111111-2222-7333-8444-555555555555"
CUTOFF = 1_000


class _Row:
    def __init__(self, **values: Any) -> None:
        self.__dict__.update(values)


class _Result:
    def __init__(self, rows: list[Any] | None = None, rowcount: int = 0) -> None:
        self._rows = rows or []
        self.rowcount = rowcount

    def fetchall(self) -> list[Any]:
        return self._rows

    def one_or_none(self) -> Any:
        return self._rows[0] if self._rows else None


class _FakeConn:
    def __init__(self, stored: _Row | None, *, blocked: bool = False, deletes: int = 1) -> None:
        self.stored = stored
        self.blocked = blocked
        self.deletes = deletes
        self.statements: list[str] = []

    def execute(self, statement: Any, params: dict[str, Any] | None = None) -> _Result:
        sql = str(statement)
        self.statements.append(sql)
        if sql.startswith("SELECT"):
            return _Result([self.stored] if self.stored is not None else [])
        if self.blocked:
            raise IntegrityError(sql, params, Exception('violates foreign key "collection"'))
        return _Result(rowcount=self.deletes)


class _FakeEngine:
    def __init__(self, conn: _FakeConn) -> None:
        self.conn = conn

    @contextmanager
    def begin(self) -> Any:
        yield self.conn


def _candidate(label: str = "e2e-delres-0a1b2c3d") -> Any:
    return cleanup.Candidate("organization", UUID_A, label, None)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("name", "external_id"),
    [
        ("e2e-delres-0a1b2c3d", None),
        ("tenancy-0a1b2c3d", None),
        ("erw org", "org_erw_0a1b2c3d"),
        ("lr", "org_lr_0a1b2c3d"),
    ],
)
def test_registered_organization_shapes_match(name: str, external_id: str | None) -> None:
    assert cleanup.organization_matches_shape(name, external_id)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("name", "external_id"),
    [
        ("e2e-delres-notes", None),  # prefix without the uniquifier: a human could type it
        ("Acme Inc", "org_2abcDEF"),
        ("tenancy-", None),
        (None, None),
    ],
)
def test_a_human_or_idp_organization_is_never_a_candidate(
    name: str | None, external_id: str | None
) -> None:
    assert not cleanup.organization_matches_shape(name, external_id)


@pytest.mark.unit
def test_the_finder_returns_only_registered_shapes() -> None:
    rows = [
        _Row(uuid=UUID_A, name="e2e-delres-0a1b2c3d", external_org_id=None),
        _Row(uuid="b", name="Acme Inc", external_org_id="org_2abcDEF"),
        _Row(uuid="c", name="e2e-delres-notes", external_org_id=None),
    ]

    class _Conn:
        def execute(self, *_: Any, **__: Any) -> _Result:
            return _Result(rows)

    found = cleanup.find_test_organizations(_Conn(), CUTOFF)
    assert [(c.resource, c.uuid) for c in found] == [("organization", UUID_A)]


@pytest.mark.unit
def test_a_registered_organization_is_deleted_with_the_cutoff_in_the_statement() -> None:
    conn = _FakeConn(_Row(name="e2e-delres-0a1b2c3d", external_org_id=None))
    deleted, failed = cleanup.delete_organizations(_FakeEngine(conn), [_candidate()], CUTOFF)
    assert (deleted, failed) == (1, False)
    delete_sql = [s for s in conn.statements if s.startswith("DELETE")]
    assert len(delete_sql) == 1 and "created_at < to_timestamp" in delete_sql[0]


@pytest.mark.unit
def test_a_row_renamed_since_discovery_is_refused_not_deleted(
    capsys: pytest.CaptureFixture[str],
) -> None:
    conn = _FakeConn(_Row(name="Acme Inc", external_org_id=None))
    deleted, failed = cleanup.delete_organizations(_FakeEngine(conn), [_candidate()], CUTOFF)
    assert (deleted, failed) == (0, True)
    assert not any(s.startswith("DELETE") for s in conn.statements)
    assert "REFUSED" in capsys.readouterr().out


@pytest.mark.unit
def test_a_row_newer_than_the_cutoff_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    conn = _FakeConn(_Row(name="e2e-delres-0a1b2c3d", external_org_id=None), deletes=0)
    deleted, failed = cleanup.delete_organizations(_FakeEngine(conn), [_candidate()], CUTOFF)
    assert (deleted, failed) == (0, True)
    assert "liveness cutoff" in capsys.readouterr().out


@pytest.mark.unit
def test_a_still_referenced_organization_is_reported_blocked_never_forced(
    capsys: pytest.CaptureFixture[str],
) -> None:
    conn = _FakeConn(_Row(name="e2e-delres-0a1b2c3d", external_org_id=None), blocked=True)
    deleted, failed = cleanup.delete_organizations(_FakeEngine(conn), [_candidate()], CUTOFF)
    assert (deleted, failed) == (0, True)
    out = capsys.readouterr().out
    assert "BLOCKED" in out and "foreign key" in out


@pytest.mark.unit
def test_an_organization_that_is_already_gone_counts_as_deleted() -> None:
    conn = _FakeConn(None)
    assert cleanup.delete_organizations(_FakeEngine(conn), [_candidate()], CUTOFF) == (1, False)
