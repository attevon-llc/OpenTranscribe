"""v501 migration + detection-arm consistency (two redundant ``media_file`` indexes dropped).

Like ``test_v486_migration_consistency`` this EXECUTES the revision's SQL, twice, because the
startup runner stamps untracked databases by schema fingerprint and so re-runs a revision over its
own partial output. The statements run on the module's own database clone (``ddl_session``) and
are rolled back.
"""

from __future__ import annotations

import re

import pytest
from sqlalchemy import inspect
from sqlalchemy import text

from tests.unit.support._migration_detection import assert_detected_at_or_after
from tests.unit.support._migration_detection import assert_follows_with_single_head
from tests.unit.support._migration_detection import load_revision_module

REVISION = "v501_drop_redundant_media_file_indexes"
DOWN_REVISION = "v500_add_pg_trgm_extension"
#: What serves the two dropped indexes' queries afterwards (the revision's docstring).
COVERING = ("media_file_uuid_key", "ix_media_file_takedown_review")


def _indexes(conn) -> set[str]:
    return {
        str(r[0])
        for r in conn.execute(
            text("SELECT indexname FROM pg_indexes WHERE tablename = 'media_file'")
        )
    }


def test_revision_chain_has_one_head():
    assert_follows_with_single_head(REVISION, DOWN_REVISION)


def test_vendor_neutral_and_names_what_it_drops():
    module = load_revision_module(REVISION)
    assert not re.search(r"clerk|stripe", module.__doc__ + module.UPGRADE_SQL, re.IGNORECASE)
    for name in module.DROPPED_INDEXES:
        assert f"DROP INDEX IF EXISTS {name};" in module.UPGRADE_SQL
        assert f"CREATE INDEX IF NOT EXISTS {name}" in module.DOWNGRADE_SQL


def test_the_model_declares_no_plain_uuid_index():
    from app.db.base import Base

    table = Base.metadata.tables["media_file"]
    assert [i.name for i in table.indexes if [c.name for c in i.columns] == ["uuid"]] == []
    assert table.c.uuid.unique is True


def test_the_live_schema_has_neither_index_and_keeps_the_unique_one(db_session):
    """The review indexes are built after the upgrade (``list_indexes.py``), so a database only
    ``alembic upgrade head`` built may lack them; the unique constraint's index never."""
    module = load_revision_module(REVISION)
    live = _indexes(db_session.connection())
    assert live.isdisjoint(module.DROPPED_INDEXES)
    assert "media_file_uuid_key" in live


def test_nothing_depends_on_either_index(ddl_session):
    """No constraint uses them and no object depends on them, so the drop removes nothing else."""
    module = load_revision_module(REVISION)
    conn = ddl_session.connection()
    try:
        conn.execute(text(module.DOWNGRADE_SQL))
        names = list(module.DROPPED_INDEXES)
        users = conn.execute(
            text(
                "SELECT conname FROM pg_constraint WHERE conindid = ANY("
                "SELECT CAST(i AS regclass) FROM unnest(CAST(:n AS text[])) AS i)"
            ),
            {"n": names},
        ).all()
        dependents = conn.execute(
            text(
                "SELECT pg_describe_object(classid, objid, objsubid) FROM pg_depend "
                "WHERE refobjid = ANY("
                "SELECT CAST(i AS regclass) FROM unnest(CAST(:n AS text[])) AS i)"
            ),
            {"n": names},
        ).all()
        assert set(names) <= _indexes(conn)
    finally:
        ddl_session.rollback()

    assert users == []
    assert dependents == []


def test_the_upgrade_drops_both_and_is_idempotent(ddl_session):
    module = load_revision_module(REVISION)
    conn = ddl_session.connection()
    try:
        conn.execute(text(module.DOWNGRADE_SQL))
        assert set(module.DROPPED_INDEXES) <= _indexes(conn)

        conn.execute(text(module.UPGRADE_SQL))
        conn.execute(text(module.UPGRADE_SQL))

        live = _indexes(conn)
    finally:
        ddl_session.rollback()

    assert live.isdisjoint(module.DROPPED_INDEXES)
    assert set(COVERING) <= live


def test_the_downgrade_restores_both_twice(ddl_session):
    module = load_revision_module(REVISION)
    conn = ddl_session.connection()
    try:
        conn.execute(text(module.DOWNGRADE_SQL))
        conn.execute(text(module.DOWNGRADE_SQL))
        defs = {
            str(r[0]): str(r[1])
            for r in conn.execute(
                text("SELECT indexname, indexdef FROM pg_indexes WHERE indexname = ANY(:n)"),
                {"n": list(module.DROPPED_INDEXES)},
            )
        }
    finally:
        ddl_session.rollback()

    assert defs["idx_media_file_uuid"].endswith("USING btree (uuid)")
    assert defs["ix_media_file_is_quarantined"].endswith(
        "USING btree (is_quarantined) WHERE (is_quarantined = true)"
    )


def test_detection_arm_returns_v501_or_later_on_current_schema(db_session):
    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


@pytest.mark.parametrize("left", ["idx_media_file_uuid", "ix_media_file_is_quarantined"])
def test_detection_stamps_an_earlier_revision_while_either_is_left(ddl_session, left):
    from app.db.migrations import _detect_schema_version

    module = load_revision_module(REVISION)
    conn = ddl_session.connection()
    try:
        conn.execute(text(module.DOWNGRADE_SQL))
        for name in module.DROPPED_INDEXES:
            if name != left:
                conn.execute(text(f"DROP INDEX {name}"))
        detected = _detect_schema_version(conn, inspect(conn).get_table_names())
    finally:
        ddl_session.rollback()

    assert detected != REVISION
