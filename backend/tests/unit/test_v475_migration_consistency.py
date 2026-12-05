"""v475 migration + detection-arm consistency (``search_index_run``, issue #1232 Lane A).

The first two tests are static. The rest run the revision's real SQL in a PRIVATE scratch
database (precedent: ``test_v474_migration_consistency.py``) and take the suite DDL lock
EXCLUSIVE; they need Postgres and run in the wave, never in a lane.
"""

from __future__ import annotations

from typing import cast

import pytest
from sqlalchemy import Table
from sqlalchemy import inspect
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.db.base import engine as shared_engine
from app.models import search_index_run as model
from tests.db_locks import acquire_ddl_lock_exclusive
from tests.unit._migration_detection import assert_follows_with_single_head
from tests.unit._migration_detection import load_revision_module
from tests.unit._migration_detection import scratch_connection

REVISION = "v475_add_search_index_run"
DOWN_REVISION = "v474_add_chat_message_source"

_USER_TABLE = 'CREATE TABLE "user" (id SERIAL PRIMARY KEY);'

_INSERT = (
    "INSERT INTO search_index_run (uuid, state, source_index, target_index, model_name, "
    "previous_model_name, spec) VALUES (gen_random_uuid(), :state, 'a', 'b', 'm', 'p', "
    "CAST('{}' AS jsonb))"
)


def test_revision_chain_has_one_head():
    assert_follows_with_single_head(REVISION, DOWN_REVISION)


def test_the_revision_creates_the_indexes_and_checks_v475_froze():
    """v475's own DDL is frozen history; the model's current shape is v477's (its test)."""
    module = load_revision_module(REVISION)
    table = cast(Table, model.SearchIndexRun.__table__)
    frozen = {
        "uq_search_index_run_uuid",
        "uq_search_index_run_one_active",
        "ix_search_index_run_created",
        "ix_search_index_run_triggered_by",
    }
    assert frozen <= {i.name for i in table.indexes}
    for name in frozen:
        assert name in module.UPGRADE_SQL
    flat = module.UPGRADE_SQL.replace(" ", "").replace("\n", "")
    assert (
        "state IN ('building', 'swapping', 'swapped', 'failed', 'cancelled', 'rolled_back', "
        "'retired')"
    ).replace(" ", "") in flat
    assert model.KIND_CHECK_SQL in module.UPGRADE_SQL
    [fk] = table.columns["triggered_by"].foreign_keys
    assert fk.ondelete == "SET NULL"
    assert "clerk" not in module.UPGRADE_SQL.lower()
    assert "stripe" not in module.UPGRADE_SQL.lower()


def test_detection_arm_returns_v475_or_later_on_current_schema(db_session):
    from tests.unit._migration_detection import assert_detected_at_or_after

    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


def test_only_one_run_may_be_active_and_the_state_is_checked():
    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v475") as conn:
            conn.execute(text(_USER_TABLE))
            conn.execute(text(module.UPGRADE_SQL))
            conn.execute(text(module.UPGRADE_SQL))
            conn.execute(text(_INSERT), {"state": "building"})
            conn.execute(text(_INSERT), {"state": "retired"})
            with pytest.raises(IntegrityError, match="uq_search_index_run_one_active"):
                with conn.begin_nested():
                    conn.execute(text(_INSERT), {"state": "swapped"})
            with pytest.raises(IntegrityError, match="ck_search_index_run_state"):
                with conn.begin_nested():
                    conn.execute(text(_INSERT), {"state": "paused"})
            count = conn.execute(text("SELECT count(*) FROM search_index_run")).scalar_one()
            assert count == 2


def test_the_downgrade_drops_the_table_and_is_repeatable():
    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v475") as conn:
            conn.execute(text(_USER_TABLE))
            conn.execute(text(module.UPGRADE_SQL))
            conn.execute(text(module.DOWNGRADE_SQL))
            conn.execute(text(module.DOWNGRADE_SQL))
            assert "search_index_run" not in inspect(conn).get_table_names()
