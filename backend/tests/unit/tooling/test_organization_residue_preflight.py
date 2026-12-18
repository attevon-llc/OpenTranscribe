"""The session refuses a database that already holds an active organization."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy import text

from tests.fixtures import organization_residue


@pytest.fixture
def engine():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE organization (id INTEGER PRIMARY KEY, name TEXT, "
                "is_active BOOLEAN NOT NULL DEFAULT 1, created_at TEXT)"
            )
        )
    yield engine
    engine.dispose()


def _add(engine, name: str, *, active: bool = True) -> None:
    with engine.begin() as conn:
        conn.execute(
            text("INSERT INTO organization (name, is_active, created_at) VALUES (:n, :a, :c)"),
            {"n": name, "a": active, "c": "2026-11-10 12:00:00"},
        )


def test_a_committed_active_organization_stops_the_session_and_is_named(engine) -> None:
    _add(engine, "e2e-delres-0a1b2c3d")
    problem = organization_residue.residue_problem(engine, "auto", {})
    assert problem is not None
    assert "e2e-delres-0a1b2c3d" in problem and "cleanup-test-data.py" in problem


def test_an_empty_table_lets_the_session_run(engine) -> None:
    assert organization_residue.residue_problem(engine, "auto", {}) is None


def test_an_inactive_organization_does_not_flip_tenancy_so_it_is_not_residue(engine) -> None:
    _add(engine, "tenancy-0a1b2c3d", active=False)
    assert organization_residue.residue_problem(engine, "auto", {}) is None


@pytest.mark.parametrize("mode", ["single", "multi", "SINGLE"])
def test_a_forced_tenancy_mode_is_not_affected_by_organizations(engine, mode: str) -> None:
    _add(engine, "e2e-delres-0a1b2c3d")
    assert organization_residue.residue_problem(engine, mode, {}) is None


def test_the_override_names_its_reason_and_lets_the_session_run(engine, capsys) -> None:
    _add(engine, "Acme")
    env = {organization_residue.ALLOW_VARIABLE: "deliberately multi-tenant dev copy"}
    assert organization_residue.residue_problem(engine, "auto", env) is None
    assert "deliberately multi-tenant dev copy" in capsys.readouterr().err


def test_a_database_without_the_table_is_not_applicable(capsys) -> None:
    bare = create_engine("sqlite://")
    try:
        assert organization_residue.residue_problem(bare, "auto", {}) is None
    finally:
        bare.dispose()
    assert "not applicable" in capsys.readouterr().err


def test_many_rows_are_summarised_not_dumped(engine) -> None:
    for i in range(14):
        _add(engine, f"e2e-delres-{i:08x}")
    problem = organization_residue.residue_problem(engine, "auto", {})
    assert problem is not None and "14 active organization(s)" in problem and "+4 more" in problem


def test_the_session_start_hook_runs_the_check() -> None:
    # The check does nothing unless the root conftest calls it before any test.
    from pathlib import Path

    source = (Path(__file__).resolve().parents[2] / "conftest.py").read_text(encoding="utf-8")
    assert "organization_residue.run_preflight()" in source
