"""v476 migration + detection-arm consistency (embedding spaces, issue #978 SM-A).

The first tests are static. The rest run the revision's real ``upgrade()`` / ``downgrade()`` in a
PRIVATE scratch database (precedent: ``test_v475_migration_consistency.py``) and take the suite
DDL lock EXCLUSIVE; they need Postgres and run in the wave, never in a lane.
"""

from __future__ import annotations

from typing import cast

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Table
from sqlalchemy import inspect
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.db.base import engine as shared_engine
from app.models import search_embedding_space as model
from app.models import search_index_run as run_model
from tests.db_locks import acquire_ddl_lock_exclusive
from tests.unit._migration_detection import assert_follows_with_single_head
from tests.unit._migration_detection import load_revision_module
from tests.unit._migration_detection import scratch_connection

REVISION = "v476_add_search_embedding_spaces"
DOWN_REVISION = "v475_add_search_index_run"

_PREREQUISITES = """
CREATE TABLE "user" (id SERIAL PRIMARY KEY);
CREATE TABLE organization (id SERIAL PRIMARY KEY);
CREATE TABLE system_settings (id SERIAL PRIMARY KEY, key VARCHAR(100) UNIQUE, value TEXT);
"""

_RUN = (
    "INSERT INTO search_index_run (uuid, kind, state, source_index, target_index, model_name, "
    "previous_model_name, spec, target_space_id) VALUES (gen_random_uuid(), :kind, 'building', "
    "'a', 'b', 'm', 'p', CAST('{}' AS jsonb), :target)"
)


def _scratch_at_v475(conn) -> None:
    conn.execute(text(_PREREQUISITES))
    conn.execute(text(load_revision_module("v475_add_search_index_run").UPGRADE_SQL))


def _run(conn, fn) -> None:
    with Operations.context(MigrationContext.configure(conn)):
        fn()


def test_revision_chain_has_one_head():
    assert_follows_with_single_head(REVISION, DOWN_REVISION)


def test_the_models_declare_what_the_revision_creates():
    module = load_revision_module(REVISION)
    spaces = cast(Table, model.SearchEmbeddingSpace.__table__)
    tenants = cast(Table, model.SearchTenantSpace.__table__)
    for table in (spaces, tenants):
        for index in table.indexes:
            assert index.name in module.CREATE_TABLES_SQL, index.name
    flat = module.CREATE_TABLES_SQL.replace(" ", "").replace("\n", "")
    for body in (
        model.SPACE_STATE_CHECK_SQL,
        model.TENANT_PENDING_CHECK_SQL,
        model.TENANT_GENERATION_CHECK_SQL,
    ):
        assert body.replace(" ", "") in flat, body
    assert run_model.TENANT_MOVE_CHECK_SQL in module.EXTEND_RUN_SQL
    for name in (
        "fk_search_index_run_organization",
        "fk_search_index_run_source_space",
        "fk_search_index_run_target_space",
    ):
        assert name in module.EXTEND_RUN_SQL
    [fk] = tenants.columns["organization_id"].foreign_keys
    assert fk.ondelete == "CASCADE"
    assert "clerk" not in module.CREATE_TABLES_SQL.lower() + module.EXTEND_RUN_SQL.lower()
    assert "stripe" not in module.CREATE_TABLES_SQL.lower() + module.EXTEND_RUN_SQL.lower()


def test_detection_arm_returns_v476_or_later_on_current_schema(db_session):
    from tests.unit._migration_detection import assert_detected_at_or_after

    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


def test_upgrade_seeds_the_personal_row_from_the_setting_and_replays_cleanly():
    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v476") as conn:
            _scratch_at_v475(conn)
            conn.execute(
                text(
                    "INSERT INTO system_settings (key, value) VALUES "
                    "('search.embedding_model', 'huggingface/sentence-transformers/all-mpnet-base-v2'), "
                    "('search.embedding_dimension', '768')"
                )
            )
            _run(conn, module.upgrade)
            _run(conn, module.upgrade)
            [row] = conn.execute(
                text(
                    "SELECT t.organization_id, s.space_key, s.state, s.spec->>'model', "
                    "s.spec->>'fingerprint' FROM search_tenant_space t "
                    "JOIN search_embedding_space s ON s.id = t.space_id"
                )
            ).all()
            key, spec = module.seed_space(
                "huggingface/sentence-transformers/all-mpnet-base-v2", "768"
            )
            assert row == (
                None,
                key,
                "live",
                "sentence-transformers/all-mpnet-base-v2",
                spec["fingerprint"],
            )
            assert (
                conn.execute(text("SELECT count(*) FROM search_embedding_space")).scalar_one() == 1
            )


def test_upgrade_with_no_setting_seeds_the_default_model():
    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v476") as conn:
            _scratch_at_v475(conn)
            _run(conn, module.upgrade)
            key = conn.execute(text("SELECT space_key FROM search_embedding_space")).scalar_one()
            assert key == module.seed_space(None, None)[0]


def test_exactly_one_personal_row_one_row_per_org_and_the_run_rules():
    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v476") as conn:
            _scratch_at_v475(conn)
            conn.execute(text("INSERT INTO organization DEFAULT VALUES"))
            _run(conn, module.upgrade)
            space = conn.execute(text("SELECT id FROM search_embedding_space")).scalar_one()
            insert = (
                "INSERT INTO search_tenant_space (uuid, organization_id, space_id) "
                "VALUES (gen_random_uuid(), :org, :space)"
            )
            with pytest.raises(IntegrityError, match="uq_search_tenant_space_personal"):
                with conn.begin_nested():
                    conn.execute(text(insert), {"org": None, "space": space})
            conn.execute(text(insert), {"org": 1, "space": space})
            with pytest.raises(IntegrityError, match="uq_search_tenant_space_org"):
                with conn.begin_nested():
                    conn.execute(text(insert), {"org": 1, "space": space})
            with pytest.raises(IntegrityError, match="ck_search_tenant_space_pending"):
                with conn.begin_nested():
                    conn.execute(
                        text(
                            "UPDATE search_tenant_space SET pending_space_id = space_id WHERE organization_id = 1"
                        )
                    )
            with pytest.raises(IntegrityError, match="ck_search_embedding_space_state"):
                with conn.begin_nested():
                    conn.execute(
                        text(
                            "INSERT INTO search_embedding_space (uuid, space_key, spec, state) "
                            "VALUES (gen_random_uuid(), 'x', CAST('{}' AS jsonb), 'paused')"
                        )
                    )
            with pytest.raises(IntegrityError, match="ck_search_index_run_tenant_move"):
                with conn.begin_nested():
                    conn.execute(text(_RUN), {"kind": "tenant_move", "target": None})
            # Accepted, then rolled back: v475's uq_search_index_run_one_active admits one
            # active run, so keeping it would make the FK probe below meet that index first.
            accepted = conn.begin_nested()
            conn.execute(text(_RUN), {"kind": "tenant_move", "target": space})
            accepted.rollback()
            with pytest.raises(IntegrityError, match="fk_search_index_run_target_space"):
                with conn.begin_nested():
                    conn.execute(text(_RUN), {"kind": "copy", "target": space + 999})


def test_the_downgrade_drops_both_tables_and_the_run_columns_and_is_repeatable():
    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v476") as conn:
            _scratch_at_v475(conn)
            _run(conn, module.upgrade)
            _run(conn, module.downgrade)
            _run(conn, module.downgrade)
            inspector = inspect(conn)
            tables = set(inspector.get_table_names())
            assert not {"search_embedding_space", "search_tenant_space"} & tables
            columns = {c["name"] for c in inspector.get_columns("search_index_run")}
            assert not {"organization_id", "source_space_id", "target_space_id"} & columns
