"""v492 migration + detection-arm consistency (``usage_event.llm_config_id``, plan section 7.3).

The last test runs the revision's real SQL in a PRIVATE scratch database and takes the suite DDL
lock EXCLUSIVE; it needs Postgres.
"""

from __future__ import annotations

from typing import cast

import pytest
from sqlalchemy import Table
from sqlalchemy import inspect
from sqlalchemy import text

from app.db.base import engine as shared_engine
from app.db.llm_usage_indexes import LLM_CONFIG_TIME
from app.models.usage_event import UsageEvent
from tests.db_locks import acquire_ddl_lock_exclusive
from tests.unit._migration_detection import assert_detected_at_or_after
from tests.unit._migration_detection import assert_follows_with_single_head
from tests.unit._migration_detection import load_revision_module
from tests.unit._migration_detection import scratch_connection

pytestmark = pytest.mark.unit

REVISION = "v492_add_usage_event_llm_config"
DOWN_REVISION = "v491_add_llm_connection_health"

_BASE_SQL = """
CREATE TABLE user_llm_settings (id SERIAL PRIMARY KEY);
CREATE TABLE usage_event (id SERIAL PRIMARY KEY, event_type text);
INSERT INTO user_llm_settings DEFAULT VALUES;
INSERT INTO usage_event (event_type) VALUES ('chat.tokens'), ('summary.tokens');
"""


def test_revision_chain_has_one_head():
    assert_follows_with_single_head(REVISION, DOWN_REVISION)


def test_the_revision_builds_no_index_itself_and_the_spec_matches_the_model():
    """The partial index is built CONCURRENTLY by the runner after the upgrade (v480's way)."""
    assert "CREATE INDEX" not in load_revision_module(REVISION).UPGRADE_SQL
    assert LLM_CONFIG_TIME.create_sql() == (
        "CREATE INDEX CONCURRENTLY ix_usage_event_llm_config_time "
        "ON usage_event (llm_config_id, created_at) WHERE llm_config_id IS NOT NULL"
    )
    index = next(
        i for i in cast(Table, UsageEvent.__table__).indexes if i.name == LLM_CONFIG_TIME.name
    )
    assert [c.name for c in index.columns] == list(LLM_CONFIG_TIME.columns)
    assert "llm_config_id IS NOT NULL" in str(index.dialect_options["postgresql"]["where"])


def test_the_model_declares_the_column_and_the_foreign_key_by_name():
    table = cast(Table, UsageEvent.__table__)
    assert table.columns["llm_config_id"].nullable is True
    foreign = next(iter(table.columns["llm_config_id"].foreign_keys))
    assert foreign.name == "fk_usage_event_llm_config"
    assert foreign.ondelete == "SET NULL"
    assert "fk_usage_event_llm_config" in load_revision_module(REVISION).UPGRADE_SQL


def test_detection_arm_returns_v492_or_later_on_current_schema(db_session):
    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


def test_upgrade_is_idempotent_keeps_rows_and_sets_null_when_a_connection_goes():
    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v492") as conn:
            conn.execute(text(_BASE_SQL))
            conn.execute(text(module.UPGRADE_SQL))
            conn.execute(text(module.UPGRADE_SQL))

            assert conn.execute(text("SELECT llm_config_id FROM usage_event")).scalars().all() == [
                None,
                None,
            ]
            conn.execute(text("UPDATE usage_event SET llm_config_id = 1 WHERE id = 1"))
            with pytest.raises(Exception, match="fk_usage_event_llm_config"):
                with conn.begin_nested():
                    conn.execute(text("UPDATE usage_event SET llm_config_id = 99 WHERE id = 2"))

            conn.execute(text("DELETE FROM user_llm_settings WHERE id = 1"))
            assert conn.execute(text("SELECT count(*) FROM usage_event")).scalar() == 2
            assert conn.execute(text("SELECT count(llm_config_id) FROM usage_event")).scalar() == 0

            conn.execute(text(module.DOWNGRADE_SQL))
            conn.execute(text(module.DOWNGRADE_SQL))
            columns = {c["name"] for c in inspect(conn).get_columns("usage_event")}
            assert "llm_config_id" not in columns
