"""``PgCatalog`` against a REAL Postgres: every question, its scope, and a missing table.

The unit file ``tests/unit/db/test_schema_catalog.py`` pins the reflection half on SQLite and the
text and bound parameters of the ``pg_catalog`` lookups. This proves the lookups answer
correctly on the engine itself, on a throwaway container (see ``test_v436_lite_settings_migration``).
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.db.schema_detect.catalog import PgCatalog
from tests.fixtures.db_locks import acquire_ddl_lock_exclusive
from tests.integration import test_v436_lite_settings_migration as _pg_harness

pytestmark = pytest.mark.integration

# Re-exported by assignment so pytest finds the container fixture in this module.
throwaway_pg = _pg_harness.throwaway_pg

_DDL = (
    "CREATE TYPE mood AS ENUM ('calm', 'edgy')",
    'CREATE TABLE "user" (id integer PRIMARY KEY, uuid varchar(36), note text)',
    "CREATE TABLE widget (id integer PRIMARY KEY, uuid uuid, mood mood, "
    "user_id integer, CONSTRAINT ck_widget_id CHECK (id > 0), "
    "CONSTRAINT widget_user_id_fkey FOREIGN KEY (user_id) "
    'REFERENCES "user" (id) ON DELETE SET NULL)',
    "CREATE INDEX ix_widget_user ON widget (user_id)",
    "CREATE FUNCTION widget_guard() RETURNS trigger LANGUAGE plpgsql AS "
    "$$ BEGIN RETURN NEW; END $$",
    "CREATE TRIGGER trg_widget_guard BEFORE INSERT ON widget "
    "FOR EACH ROW EXECUTE FUNCTION widget_guard()",
    "CREATE TABLE system_settings (key text PRIMARY KEY)",
    "INSERT INTO system_settings VALUES ('present.key')",
    "CREATE SCHEMA elsewhere",
    "CREATE TABLE elsewhere.hidden (id integer, other_only text)",
)


@pytest.fixture
def conn(throwaway_pg):
    db, engine = _pg_harness._new_database(throwaway_pg, "catalog")
    try:
        with engine.begin() as setup:
            for statement in _DDL:
                setup.execute(text(statement))
        with engine.connect() as connection:
            yield connection
    finally:
        engine.dispose()


def test_columns_follow_the_default_schema_and_a_missing_table_is_false(conn):
    cat = PgCatalog(conn)
    assert cat.has_column("widget", "user_id")
    assert not cat.has_column("widget", "nope")
    assert not cat.has_column("never_created", "id")
    assert not cat.has_column("hidden", "id"), "a table of another schema is not seen"


def test_varchar_and_native_uuid_are_told_apart_from_their_lookalikes(conn):
    cat = PgCatalog(conn)
    assert cat.has_varchar_column("user", "uuid")
    assert not cat.has_varchar_column("user", "note"), "text is not character varying"
    assert not cat.has_varchar_column("widget", "mood"), "a native enum is not character varying"
    assert cat.has_non_native_uuid_column(), "user.uuid is still varchar"
    acquire_ddl_lock_exclusive(conn)
    conn.execute(text('ALTER TABLE "user" DROP COLUMN uuid'))
    conn.commit()
    assert not PgCatalog(conn).has_non_native_uuid_column()


def test_named_objects_are_found_and_absent_ones_are_not(conn):
    cat = PgCatalog(conn)
    assert cat.has_index("ix_widget_user")
    assert cat.has_index("ix_widget_user", table="widget")
    assert not cat.has_index("ix_widget_user", table="user")
    assert cat.has_constraint("ck_widget_id")
    assert not cat.has_constraint("ck_missing")
    assert cat.has_constraint("ck_widget_id", definition_contains="id > 0")
    assert not cat.has_constraint("ck_widget_id", definition_contains="saml")
    assert cat.has_constraint("widget_user_id_fkey", on_delete_set_null=True)
    assert not cat.has_constraint("ck_widget_id", on_delete_set_null=True)
    assert cat.has_set_null_foreign_key("widget", "user")
    assert not cat.has_set_null_foreign_key("user", "widget")
    assert not cat.has_set_null_foreign_key("never_created", "user")
    assert cat.has_trigger("trg_widget_guard")
    assert cat.has_trigger("trg_widget_guard", definition_contains="widget_guard")
    assert not cat.has_trigger("trg_missing")
    assert cat.has_function("widget_guard")
    assert not cat.has_function("missing_function")
    assert cat.has_type("mood")
    assert cat.has_enum_label("mood", "edgy")
    assert not cat.has_enum_label("mood", "grumpy")


def test_settings_and_row_markers_read_user_tables(conn):
    cat = PgCatalog(conn)
    assert cat.has_setting("present.key")
    assert not cat.has_setting("absent.key")
    assert cat.has_row(
        "SELECT EXISTS(SELECT 1 FROM system_settings WHERE key = :key)", {"key": "present.key"}
    )
    assert not cat.has_row(
        "SELECT EXISTS(SELECT 1 FROM system_settings WHERE key = :key)", {"key": "absent.key"}
    )
