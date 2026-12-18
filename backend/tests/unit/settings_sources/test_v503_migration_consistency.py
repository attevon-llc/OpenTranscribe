"""v503 migration + detection-arm consistency (seeded rows never hide a ``.env`` value).

Executes the revision's own functions on the test's session: up, a second up (the startup runner
can re-run a revision), down, and up again. Everything is rolled back. The precedence after the
upgrade (``.env`` over a seeded default) is in ``test_settings_resolver_precedence.py``.
"""

from __future__ import annotations

import json
import re

import pytest
from sqlalchemy import inspect
from sqlalchemy import text

from tests.unit.support._migration_detection import assert_detected_at_or_after
from tests.unit.support._migration_detection import assert_follows_with_single_head
from tests.unit.support._migration_detection import load_revision_module

pytestmark = pytest.mark.unit

REVISION = "v503_settings_registry"
DOWN_REVISION = "v502_lowercase_user_emails"
NEXT_REVISION = "v505_drop_model_licence_acceptance_recent_index"


def test_revision_chain_has_one_head():
    assert_follows_with_single_head(REVISION, DOWN_REVISION)


def test_vendor_neutral_and_no_ddl():
    module = load_revision_module(REVISION)
    sql = module.DELETE_SEEDED_SQL + module.RECORD_SQL + module.DELETE_RECORD_SQL
    assert not re.search(r"clerk|stripe", module.__doc__ + sql, re.IGNORECASE)
    assert not re.search(r"\b(CREATE|DROP|ALTER)\b", sql, re.IGNORECASE)


def _record(conn, key: str) -> dict | None:
    value = conn.execute(
        text("SELECT value FROM system_settings WHERE key = :k"), {"k": key}
    ).scalar()
    return None if value is None else json.loads(value)


def test_upgrade_records_rerun_is_a_no_op_and_downgrade_removes_the_record(db_session):
    module = load_revision_module(REVISION)
    conn = db_session.connection()
    module.drop_record(conn)

    written = module.check_and_record(conn, {})

    assert written["revision"] == REVISION
    assert written["checked"] == len(module.SEEDED_DEFAULTS)
    assert written["cleared"] == []
    assert _record(conn, module.RECORD_KEY) == written
    assert module.check_and_record(conn, {}) == {}, "a re-run must change nothing"

    module.drop_record(conn)
    assert _record(conn, module.RECORD_KEY) is None
    assert module.check_and_record(conn, {})["revision"] == REVISION


def test_detection_arm_returns_v503_or_later_on_current_schema(db_session):
    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


@pytest.mark.parametrize("record_present", [True, False])
def test_detection_keys_on_the_record_row(ddl_session, record_present):
    from app.db.migrations import _detect_schema_version

    module = load_revision_module(REVISION)
    conn = ddl_session.connection()
    try:
        module.drop_record(conn)
        if record_present:
            module.check_and_record(conn, {})
        # The later revisions would make the ladder answer higher: v505 keys on its index
        # being gone, and v523 and v504 build on v505. Putting the index back stops it at v503.
        conn.execute(text(load_revision_module(NEXT_REVISION).DOWNGRADE_SQL))
        detected = _detect_schema_version(conn, inspect(conn).get_table_names())
    finally:
        ddl_session.rollback()

    assert (detected == REVISION) is record_present
