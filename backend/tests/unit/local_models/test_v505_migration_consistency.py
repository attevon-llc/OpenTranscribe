"""v505 migration + detection-arm consistency (the unused ``ix_model_licence_acceptance_recent``).

Like ``test_v501_migration_consistency`` this EXECUTES the revision's SQL, twice, because the
startup runner stamps untracked databases by schema fingerprint and so re-runs a revision over its
own partial output. The statements run on the module's own database clone (``ddl_session``) and
are rolled back.
"""

from __future__ import annotations

import re

from sqlalchemy import inspect
from sqlalchemy import text

from tests.unit.support._migration_detection import assert_detected_at_or_after
from tests.unit.support._migration_detection import assert_follows_with_single_head
from tests.unit.support._migration_detection import load_revision_module

REVISION = "v505_drop_model_licence_acceptance_recent_index"
DOWN_REVISION = "v503_settings_registry"
#: What serves the table's statements afterwards (the revision's docstring).
KEPT = "ix_model_licence_acceptance_model_version"


def _indexes(conn) -> set[str]:
    return {
        str(r[0])
        for r in conn.execute(
            text("SELECT indexname FROM pg_indexes WHERE tablename = 'model_licence_acceptance'")
        )
    }


def test_revision_chain_has_one_head():
    assert_follows_with_single_head(REVISION, DOWN_REVISION)


def test_vendor_neutral_and_names_what_it_drops():
    module = load_revision_module(REVISION)
    assert not re.search(r"clerk|stripe", module.__doc__ + module.UPGRADE_SQL, re.IGNORECASE)
    assert f"DROP INDEX IF EXISTS {module.DROPPED_INDEX};" in module.UPGRADE_SQL
    assert f"CREATE INDEX IF NOT EXISTS {module.DROPPED_INDEX}" in module.DOWNGRADE_SQL


def test_the_model_no_longer_declares_the_index():
    from app.db.base import Base

    table = Base.metadata.tables["model_licence_acceptance"]
    module = load_revision_module(REVISION)
    assert module.DROPPED_INDEX not in {i.name for i in table.indexes}
    assert KEPT in {i.name for i in table.indexes}


def test_the_live_schema_lacks_the_index_and_keeps_the_lookup_one(db_session):
    module = load_revision_module(REVISION)
    live = _indexes(db_session.connection())
    assert module.DROPPED_INDEX not in live
    assert KEPT in live


def test_nothing_depends_on_the_index(ddl_session):
    module = load_revision_module(REVISION)
    conn = ddl_session.connection()
    try:
        conn.execute(text(module.DOWNGRADE_SQL))
        users = conn.execute(
            text("SELECT conname FROM pg_constraint WHERE conindid = CAST(:n AS regclass)"),
            {"n": module.DROPPED_INDEX},
        ).all()
        dependents = conn.execute(
            text(
                "SELECT pg_describe_object(classid, objid, objsubid) FROM pg_depend "
                "WHERE refobjid = CAST(:n AS regclass)"
            ),
            {"n": module.DROPPED_INDEX},
        ).all()
        assert module.DROPPED_INDEX in _indexes(conn)
    finally:
        ddl_session.rollback()

    assert users == []
    assert dependents == []


def test_the_upgrade_drops_it_and_is_idempotent(ddl_session):
    module = load_revision_module(REVISION)
    conn = ddl_session.connection()
    try:
        conn.execute(text(module.DOWNGRADE_SQL))
        assert module.DROPPED_INDEX in _indexes(conn)
        conn.execute(text(module.UPGRADE_SQL))
        conn.execute(text(module.UPGRADE_SQL))
        live = _indexes(conn)
    finally:
        ddl_session.rollback()

    assert module.DROPPED_INDEX not in live
    assert KEPT in live


def test_the_downgrade_restores_it_as_v481_built_it_twice(ddl_session):
    module = load_revision_module(REVISION)
    conn = ddl_session.connection()
    try:
        conn.execute(text(module.DOWNGRADE_SQL))
        conn.execute(text(module.DOWNGRADE_SQL))
        indexdef = conn.execute(
            text("SELECT indexdef FROM pg_indexes WHERE indexname = :n"),
            {"n": module.DROPPED_INDEX},
        ).scalar_one()
    finally:
        ddl_session.rollback()

    assert indexdef.endswith("USING btree (accepted_at DESC, id DESC)")


def test_detection_arm_returns_v505_or_later_on_current_schema(db_session):
    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


def test_detection_stamps_an_earlier_revision_while_the_index_is_left(ddl_session):
    from app.db.migrations import _detect_schema_version

    module = load_revision_module(REVISION)
    conn = ddl_session.connection()
    try:
        conn.execute(text(module.DOWNGRADE_SQL))
        detected = _detect_schema_version(conn, inspect(conn).get_table_names())
    finally:
        ddl_session.rollback()

    assert detected != REVISION
