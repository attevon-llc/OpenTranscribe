"""v500 migration + detection-arm consistency (the ``pg_trgm`` extension for substring search).

The chain and text checks need no database. The replay runs the revision's real SQL in a PRIVATE
scratch database (no shared-schema lock): the upgrade is idempotent, a trigram index built on it
serves ``ILIKE '%x%'``, and the downgrade drops the indexes and then the extension, refusing to
take an extension something else depends on (no ``CASCADE``).
"""

from __future__ import annotations

import re

import pytest
from sqlalchemy import inspect
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.unit.support._migration_detection import assert_detected_at_or_after
from tests.unit.support._migration_detection import assert_follows_with_single_head
from tests.unit.support._migration_detection import load_revision_module
from tests.unit.support._migration_detection import scratch_connection

REVISION = "v500_add_pg_trgm_extension"
DOWN_REVISION = "v499_add_data_subject_request_and_export"


def test_revision_chain_has_one_head():
    assert_follows_with_single_head(REVISION, DOWN_REVISION)


def test_vendor_neutral_and_idempotent():
    module = load_revision_module(REVISION)
    assert not re.search(r"clerk|stripe", module.__doc__ + module.UPGRADE_SQL, re.IGNORECASE)
    assert module.UPGRADE_SQL == "CREATE EXTENSION IF NOT EXISTS pg_trgm;"
    assert "CASCADE" not in module.DOWNGRADE_SQL.upper()
    assert module.DOWNGRADE_SQL.rstrip().endswith("DROP EXTENSION IF EXISTS pg_trgm;")
    assert module.DOWNGRADE_SQL.index("DROP INDEX") < module.DOWNGRADE_SQL.index("DROP EXTENSION")


def test_detection_arm_returns_v500_or_later_on_current_schema(db_session):
    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


def _installed(conn) -> bool:
    return bool(
        conn.execute(
            text("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm')")
        ).scalar()
    )


def test_the_migrated_suite_database_has_the_extension_and_the_trigram_indexes(db_session):
    from app.db.trigram_indexes import TRIGRAM_INDEXES

    conn = db_session.connection()
    assert _installed(conn)
    live = {
        str(r[0]): str(r[1])
        for r in conn.execute(
            text("SELECT indexname, indexdef FROM pg_indexes WHERE indexname = ANY(:n)"),
            {"n": [s.name for s in TRIGRAM_INDEXES]},
        )
    }
    assert set(live) == {s.name for s in TRIGRAM_INDEXES}
    assert all("USING gin" in d and "gin_trgm_ops" in d for d in live.values()), live


def test_upgrade_is_idempotent_and_the_indexes_it_enables_serve_ilike():
    module = load_revision_module(REVISION)
    with scratch_connection("ot_v500") as conn:
        assert not _installed(conn)
        conn.execute(text(module.UPGRADE_SQL))
        conn.execute(text(module.UPGRADE_SQL))
        assert _installed(conn)
        conn.execute(text("CREATE TABLE widget (id SERIAL PRIMARY KEY, name TEXT)"))
        conn.execute(
            text("INSERT INTO widget (name) SELECT 'row ' || n FROM generate_series(1, 5000) n")
        )
        conn.execute(
            text("CREATE INDEX ix_widget_name_trgm ON widget USING gin (name gin_trgm_ops)")
        )
        conn.execute(text("ANALYZE widget"))
        conn.execute(text("SET LOCAL enable_seqscan = off"))
        plan = "\n".join(
            str(r[0])
            for r in conn.execute(
                text("EXPLAIN SELECT id FROM widget WHERE name ILIKE '%ROW 4999%'")
            )
        )
        assert "ix_widget_name_trgm" in plan, plan


def test_downgrade_drops_the_indexes_then_the_extension_and_never_cascades():
    module = load_revision_module(REVISION)
    with scratch_connection("ot_v500") as conn:
        conn.execute(text(module.UPGRADE_SQL))
        conn.execute(text("CREATE TABLE media_file (id SERIAL PRIMARY KEY, filename TEXT)"))
        conn.execute(
            text(
                "CREATE INDEX ix_media_file_filename_trgm ON media_file "
                "USING gin (filename gin_trgm_ops)"
            )
        )
        conn.execute(text(module.DOWNGRADE_SQL))
        assert not _installed(conn)
        assert (
            conn.execute(text("SELECT to_regclass('ix_media_file_filename_trgm')")).scalar() is None
        )

        conn.execute(text(module.UPGRADE_SQL))
        conn.execute(text("CREATE TABLE other (id SERIAL PRIMARY KEY, label TEXT)"))
        conn.execute(text("CREATE INDEX ix_other_label ON other USING gin (label gin_trgm_ops)"))
        savepoint = conn.begin_nested()
        with pytest.raises(DBAPIError, match="depend"):
            conn.execute(text(module.DOWNGRADE_SQL))
        savepoint.rollback()
        assert _installed(conn), "an extension something else depends on is kept"
