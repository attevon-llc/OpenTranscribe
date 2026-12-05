"""v477 migration + detection-arm consistency (tenant-move runs, issue #978 SM-C).

The first test is static. The rest run the revision's real ``upgrade()`` / ``downgrade()`` in a
PRIVATE scratch database (precedent: ``test_v476_migration_consistency.py``) and take the suite
DDL lock EXCLUSIVE; they need Postgres and run in the wave, never in a lane.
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

REVISION = "v477_add_search_tenant_move_runs"
DOWN_REVISION = "v476_add_search_embedding_spaces"

_PREREQUISITES = """
CREATE TABLE "user" (id SERIAL PRIMARY KEY);
CREATE TABLE organization (id SERIAL PRIMARY KEY);
CREATE TABLE system_settings (id SERIAL PRIMARY KEY, key VARCHAR(100) UNIQUE, value TEXT);
"""

_RUN = (
    "INSERT INTO search_index_run (uuid, kind, state, source_index, target_index, model_name, "
    "previous_model_name, spec, organization_id, source_space_id, target_space_id) "
    "VALUES (gen_random_uuid(), :kind, :state, 'a', 'b', 'm', 'p', CAST('{}' AS jsonb), :org, "
    ":source, :target)"
)


def _scratch_at_v476(conn) -> None:
    conn.execute(text(_PREREQUISITES))
    conn.execute(text("INSERT INTO organization SELECT FROM generate_series(1, 6)"))
    conn.execute(text(load_revision_module("v475_add_search_index_run").UPGRADE_SQL))
    v476 = load_revision_module("v476_add_search_embedding_spaces")
    conn.execute(text(v476.CREATE_TABLES_SQL))
    conn.execute(text(v476.EXTEND_RUN_SQL))
    for key in ("one", "two"):
        conn.execute(
            text(
                "INSERT INTO search_embedding_space (uuid, space_key, spec, state) "
                "VALUES (gen_random_uuid(), :key, CAST('{}' AS jsonb), 'live')"
            ),
            {"key": key},
        )


def _insert(conn, **values) -> None:
    params = {"kind": "tenant_move", "state": "building", "org": None, "source": 1, "target": 2}
    conn.execute(text(_RUN), {**params, **values})


def _apply(conn, fn) -> None:
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    with Operations.context(MigrationContext.configure(conn)):
        fn()


def test_revision_chain_has_one_head():
    assert_follows_with_single_head(REVISION, DOWN_REVISION)


def test_the_model_declares_what_the_revision_creates():
    module = load_revision_module(REVISION)
    table = cast(Table, model.SearchIndexRun.__table__)
    flat = module.UPGRADE_SQL.replace(" ", "").replace("\n", "")
    for name in {i.name for i in table.indexes} - {
        "uq_search_index_run_uuid",
        "ix_search_index_run_created",
        "ix_search_index_run_triggered_by",
    }:
        assert name in module.UPGRADE_SQL
    # The slot predicate and the open-move predicate are the model's, character for character.
    for body in (model.ACTIVE_STATES_SQL, model.OPEN_MOVE_ORG_SQL, model.OPEN_MOVE_SQL):
        assert " ".join(body.split()).replace(" ", "") in flat, body
    for body in (model.STATE_CHECK_SQL, model.TENANT_MOVE_SOURCE_CHECK_SQL):
        assert body.replace(" ", "") in flat, body
    assert model.SWAPPED_MOVE_SQL.replace(" ", "") in flat
    assert "clerk" not in module.UPGRADE_SQL.lower()
    assert "stripe" not in module.UPGRADE_SQL.lower()


def test_detection_arm_returns_v477_or_later_on_current_schema(db_session):
    from tests.unit._migration_detection import assert_detected_at_or_after

    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


def test_one_open_move_per_tenant_and_the_checks():
    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v477") as conn:
            _scratch_at_v476(conn)
            conn.execute(text("INSERT INTO organization DEFAULT VALUES"))
            _apply(conn, module.upgrade)
            _insert(conn, state="swapped", org=1)
            with pytest.raises(IntegrityError, match="uq_search_index_run_open_move_org"):
                with conn.begin_nested():
                    _insert(conn, state="swapped", org=1)
            _insert(conn, state="swapped", org=None)
            with pytest.raises(IntegrityError, match="uq_search_index_run_open_move_personal"):
                with conn.begin_nested():
                    _insert(conn, state="swapped", org=None)
            _insert(conn, state="retired", org=1)
            with pytest.raises(IntegrityError, match="ck_search_index_run_move_source"):
                with conn.begin_nested():
                    _insert(conn, source=None, state="failed", org=1)
            with pytest.raises(IntegrityError, match="ck_search_index_run_state"):
                with conn.begin_nested():
                    _insert(conn, state="paused", org=1)


def test_a_rebuild_in_its_window_holds_the_slot_and_a_move_in_its_window_does_not():
    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v477") as conn:
            _scratch_at_v476(conn)
            _apply(conn, module.upgrade)
            _insert(conn, kind="rebuild", state="swapped", source=None, target=None)
            with pytest.raises(IntegrityError, match="uq_search_index_run_one_active"):
                with conn.begin_nested():
                    _insert(conn, kind="tenant_move", state="building", org=3)
            conn.execute(text("UPDATE search_index_run SET state = 'retired'"))
            _insert(conn, kind="tenant_move", state="swapped", org=3)
            _insert(conn, kind="tenant_move", state="building", org=4)
            with pytest.raises(IntegrityError, match="uq_search_index_run_one_active"):
                with conn.begin_nested():
                    _insert(conn, kind="rebuild", state="building", source=None, target=None)


def test_the_downgrade_ends_open_moves_restores_the_old_rule_and_is_repeatable():
    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v477") as conn:
            _scratch_at_v476(conn)
            _apply(conn, module.upgrade)
            _insert(conn, kind="tenant_move", state="swapped", org=3)
            _insert(conn, kind="tenant_move", state="rolling_back", org=4)
            _apply(conn, module.downgrade)
            _apply(conn, module.downgrade)
            states = {r[0] for r in conn.execute(text("SELECT state FROM search_index_run"))}
            assert states == {"failed"}
            names = {i["name"] for i in inspect(conn).get_indexes("search_index_run")}
            assert (
                not {
                    "uq_search_index_run_open_move_org",
                    "uq_search_index_run_open_move_personal",
                    "ix_search_index_run_tenant_created",
                    "ix_search_index_run_swapped_moves",
                }
                & names
            )
            _insert(conn, kind="rebuild", state="swapped", source=None, target=None)
            with pytest.raises(IntegrityError, match="uq_search_index_run_one_active"):
                with conn.begin_nested():
                    _insert(conn, kind="tenant_move", state="swapped", org=5)
