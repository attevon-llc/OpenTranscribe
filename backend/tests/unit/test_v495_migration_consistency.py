"""v495 migration + detection-arm consistency (``user_llm_settings.is_enabled``).

The last test runs the revision's real SQL in a PRIVATE scratch database and takes the suite DDL
lock EXCLUSIVE; it needs Postgres.
"""

from __future__ import annotations

from typing import cast

import pytest
from sqlalchemy import Table
from sqlalchemy import inspect
from sqlalchemy import text
from sqlalchemy.schema import DefaultClause

from app.db.base import engine as shared_engine
from app.models.user_llm_settings import UserLLMSettings
from tests.db_locks import acquire_ddl_lock_exclusive
from tests.unit._migration_detection import assert_detected_at_or_after
from tests.unit._migration_detection import assert_follows_with_single_head
from tests.unit._migration_detection import load_revision_module
from tests.unit._migration_detection import scratch_connection

pytestmark = pytest.mark.unit

REVISION = "v495_add_llm_connection_is_enabled"
DOWN_REVISION = "v494_add_media_file_source_kind"

_BASE_SQL = """
CREATE TABLE user_llm_settings (id SERIAL PRIMARY KEY, user_id int, name text);
INSERT INTO user_llm_settings (user_id, name) VALUES (1, 'a'), (1, 'b');
"""


def test_revision_chain_has_one_head():
    assert_follows_with_single_head(REVISION, DOWN_REVISION)


def test_the_model_declares_the_column_the_revision_adds():
    column = cast(Table, UserLLMSettings.__table__).columns["is_enabled"]
    assert column.nullable is False
    assert isinstance(column.server_default, DefaultClause)
    assert str(column.server_default.arg) == "true"
    assert "is_enabled" in load_revision_module(REVISION).UPGRADE_SQL


def test_the_revision_builds_no_index():
    """Connections are read by primary key, uuid or user_id; each already has an index."""
    assert "INDEX" not in load_revision_module(REVISION).UPGRADE_SQL.upper()


def test_detection_arm_returns_v495_or_later_on_current_schema(db_session):
    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


def test_upgrade_is_idempotent_and_every_existing_connection_stays_enabled():
    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v495") as conn:
            conn.execute(text(_BASE_SQL))
            conn.execute(text(module.UPGRADE_SQL))
            conn.execute(text(module.UPGRADE_SQL))

            assert conn.execute(
                text("SELECT is_enabled FROM user_llm_settings")
            ).scalars().all() == [
                True,
                True,
            ]
            conn.execute(text("INSERT INTO user_llm_settings (user_id, name) VALUES (2, 'c')"))
            assert (
                conn.execute(
                    text("SELECT is_enabled FROM user_llm_settings WHERE name = 'c'")
                ).scalar_one()
                is True
            )

            conn.execute(text(module.DOWNGRADE_SQL))
            conn.execute(text(module.DOWNGRADE_SQL))
            columns = {c["name"] for c in inspect(conn).get_columns("user_llm_settings")}
            assert "is_enabled" not in columns
