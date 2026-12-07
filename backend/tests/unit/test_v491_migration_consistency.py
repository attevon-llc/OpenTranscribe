"""v491 migration + detection-arm consistency (connection health, provider options, plan 7.2).

The last test runs the revision's real SQL in a PRIVATE scratch database and takes the suite DDL
lock EXCLUSIVE; it needs Postgres.
"""

from __future__ import annotations

from typing import cast

import pytest
from sqlalchemy import CheckConstraint
from sqlalchemy import Table
from sqlalchemy import inspect
from sqlalchemy import text

from app.core.enums import LLMErrorCode
from app.db.base import engine as shared_engine
from app.models.user_llm_settings import ERROR_CODES
from app.models.user_llm_settings import UserLLMSettings
from tests.db_locks import acquire_ddl_lock_exclusive
from tests.unit._migration_detection import assert_detected_at_or_after
from tests.unit._migration_detection import assert_follows_with_single_head
from tests.unit._migration_detection import load_revision_module
from tests.unit._migration_detection import scratch_connection

pytestmark = pytest.mark.unit

REVISION = "v491_add_llm_connection_health"
DOWN_REVISION = "v490_add_llm_task_assignment"
_COLUMNS = ("last_used_at", "last_error_at", "last_error_code", "provider_options")

_BASE_SQL = "CREATE TABLE user_llm_settings (id SERIAL PRIMARY KEY, name text);"


def test_revision_chain_has_one_head():
    assert_follows_with_single_head(REVISION, DOWN_REVISION)


def test_the_model_declares_the_columns_and_checks_the_revision_adds():
    table = cast(Table, UserLLMSettings.__table__)
    sql = load_revision_module(REVISION).UPGRADE_SQL
    assert [c for c in _COLUMNS if c not in table.columns or c not in sql] == []
    names = {c.name for c in table.constraints}
    assert {
        "ck_user_llm_settings_last_error_code",
        "ck_user_llm_settings_provider_options",
    } <= names
    assert all(name in sql for name in names if str(name).startswith("ck_user_llm_settings_"))
    assert all(table.columns[c].nullable for c in _COLUMNS)


def test_the_error_code_check_names_exactly_the_codes_the_enum_has():
    """The closed set is a frozen copy of ``LLMErrorCode``: adding a code needs a new revision."""
    sql = " ".join(load_revision_module(REVISION).UPGRADE_SQL.split())
    for code in LLMErrorCode:
        assert f"'{code.value}'" in sql
    assert tuple(c.value for c in LLMErrorCode) == ERROR_CODES
    constraint = next(
        c for c in cast(Table, UserLLMSettings.__table__).constraints
        if c.name == "ck_user_llm_settings_last_error_code"
    )  # fmt: skip
    assert isinstance(constraint, CheckConstraint)
    assert all(f"'{code}'" in str(constraint.sqltext) for code in ERROR_CODES)


def test_detection_arm_returns_v491_or_later_on_current_schema(db_session):
    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


def test_upgrade_is_idempotent_keeps_rows_and_enforces_the_checks():
    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v491") as conn:
            conn.execute(text(_BASE_SQL))
            conn.execute(text("INSERT INTO user_llm_settings (name) VALUES ('a'), ('b')"))
            conn.execute(text(module.UPGRADE_SQL))
            conn.execute(text(module.UPGRADE_SQL))

            rows = conn.execute(
                text(
                    "SELECT last_used_at, last_error_at, last_error_code, provider_options "
                    "FROM user_llm_settings"
                )
            ).all()
            assert [tuple(r) for r in rows] == [(None,) * 4, (None,) * 4]

            for code in ERROR_CODES:
                conn.execute(text("UPDATE user_llm_settings SET last_error_code = :c"), {"c": code})
            conn.execute(
                text("UPDATE user_llm_settings SET provider_options = CAST(:o AS jsonb)"),
                {"o": '{"project_id": "p", "region": "global"}'},
            )
            for bad in (
                "UPDATE user_llm_settings SET last_error_code = 'the provider said hello'",
                "UPDATE user_llm_settings SET provider_options = '[1]'::jsonb",
                "UPDATE user_llm_settings SET provider_options = '\"x\"'::jsonb",
            ):
                with pytest.raises(Exception, match="ck_user_llm_settings"):
                    with conn.begin_nested():
                        conn.execute(text(bad))

            conn.execute(text(module.DOWNGRADE_SQL))
            conn.execute(text(module.DOWNGRADE_SQL))
            columns = {c["name"] for c in inspect(conn).get_columns("user_llm_settings")}
            assert not set(_COLUMNS) & columns
            assert conn.execute(text("SELECT count(*) FROM user_llm_settings")).scalar() == 2
