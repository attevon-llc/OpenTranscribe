"""v504 migration + detection-arm consistency (custom vocabulary uuid, list paging indexes).

The replay test runs on ``ddl_session`` (this module's clone of the migrated template): it
downgrades, upgrades twice (the startup runner can re-run a revision) and checks the column and
the indexes each time. Needs Postgres (pending the wave run).
"""

from __future__ import annotations

import re

import pytest
from sqlalchemy import inspect
from sqlalchemy import text

from tests.unit.support._migration_detection import assert_detected_at_or_after
from tests.unit.support._migration_detection import assert_follows_with_single_head
from tests.unit.support._migration_detection import load_revision_module

pytestmark = pytest.mark.unit

REVISION = "v504_public_ids_and_list_paging"
DOWN_REVISION = "v523_erasure_ledger_complete_indexes"
INDEXES = {
    "custom_vocabulary": "uq_custom_vocabulary_uuid",
    "speaker_profile": "ix_speaker_profile_org_id_id",
    "email_notification_config": "ix_email_notification_config_name_id",
}


def test_revision_chain_has_one_head():
    assert_follows_with_single_head(REVISION, DOWN_REVISION)


def test_vendor_neutral_and_idempotent_sql():
    module = load_revision_module(REVISION)
    assert not re.search(r"clerk|stripe", module.__doc__ + module.UPGRADE_SQL, re.IGNORECASE)
    for statement in filter(str.strip, module.UPGRADE_SQL.split(";")):
        if re.search(r"\b(ADD COLUMN|CREATE)\b", statement):
            assert "IF NOT EXISTS" in statement, statement


def _shape(conn) -> tuple[bool, set[str]]:
    has_uuid = conn.execute(
        text(
            "SELECT 1 FROM information_schema.columns WHERE table_name = 'custom_vocabulary' "
            "AND column_name = 'uuid' AND is_nullable = 'NO'"
        )
    ).scalar()
    names = set(
        conn.execute(
            text("SELECT indexname FROM pg_indexes WHERE indexname = ANY(:n)"),
            {"n": list(INDEXES.values())},
        ).scalars()
    )
    return bool(has_uuid), names


def test_downgrade_then_upgrade_twice_backfills_every_row(ddl_session):
    module = load_revision_module(REVISION)
    conn = ddl_session.connection()
    conn.execute(
        text(
            "INSERT INTO custom_vocabulary (term, domain, is_active) "
            "VALUES ('v504-a', 'general', true), ('v504-b', 'general', true)"
        )
    )
    conn.execute(text(module.DOWNGRADE_SQL))
    assert _shape(conn) == (False, set())

    conn.execute(text(module.UPGRADE_SQL))
    conn.execute(text(module.UPGRADE_SQL))

    assert _shape(conn) == (True, set(INDEXES.values()))
    uuids = conn.execute(
        text("SELECT uuid FROM custom_vocabulary WHERE term LIKE 'v504-%'")
    ).scalars()
    values = list(uuids)
    assert len(values) == 2 and None not in values and len(set(values)) == 2


def test_detection_arm_returns_v504_or_later_on_current_schema(db_session):
    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


def test_detection_keys_on_the_email_config_index(ddl_session):
    from app.db.migrations import _detect_schema_version

    conn = ddl_session.connection()
    tables = inspect(conn).get_table_names()
    assert_detected_at_or_after(conn, tables, REVISION)
    conn.execute(text("DROP INDEX ix_email_notification_config_name_id"))
    # Every later arm builds on matches_v504, so without the index the answer is v523 for good.
    assert _detect_schema_version(conn, tables) == DOWN_REVISION
