"""v525 migration + detection-arm consistency (a takedown link can end as ``removed``, #1213).

The takedown record's status CHECK gains ``removed`` (the file was destroyed under an upheld
takedown) and the outcome-timestamp CHECK requires an ``outcome_at`` for it, like ``upheld`` and
``released``. The revision rewrites two constraints in place; the downgrade narrows them again and
refuses while a ``removed`` row exists, because narrowing under such a row would either fail
half-way or have to rewrite the legal record.

The replay tests run on ``ddl_session`` (this module's clone of the migrated template): downgrade,
upgrade twice (the startup runner can re-run a revision), and check what each state accepts.
Needs Postgres.
"""

from __future__ import annotations

import re
import uuid as uuid_pkg
from typing import cast

import pytest
from sqlalchemy import inspect
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.unit.support._migration_detection import assert_detected_at_or_after
from tests.unit.support._migration_detection import load_revision_module

pytestmark = pytest.mark.unit

REVISION = "v525_takedown_link_removed"
DOWN_REVISION = "v524_chat_scope_withdrawn"
STATUS_CHECK = "ck_takedown_notice_file_status_valid"
OUTCOME_CHECK = "ck_takedown_notice_file_outcome_at"


def _definition(conn, name: str) -> str:
    return str(
        conn.execute(
            text("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = :n"),
            {"n": name},
        ).scalar_one()
    )


def _link(conn, status: str, *, outcome: bool) -> None:
    """One notice with one link in ``status`` (no owner row is needed: the keys are snapshots)."""
    notice_id = conn.execute(
        text(
            "INSERT INTO takedown_notice (uuid, notice_type, received_at, basis) "
            "VALUES (:u, 'operator_action', now(), 'b') RETURNING id"
        ),
        {"u": uuid_pkg.uuid4()},
    ).scalar_one()
    conn.execute(
        text(
            "INSERT INTO takedown_notice_file (uuid, notice_id, file_uuid, owner_user_uuid, "
            "owner_reason, status, quarantined_at, outcome_at) "
            "VALUES (:u, :n, :f, :o, 'r', :s, now(), CASE WHEN :out THEN now() END)"
        ),
        {
            "u": uuid_pkg.uuid4(),
            "n": notice_id,
            "f": uuid_pkg.uuid4(),
            "o": uuid_pkg.uuid4(),
            "s": status,
            "out": outcome,
        },
    )


def _accepts(conn, status: str, *, outcome: bool = True) -> bool:
    savepoint = conn.begin_nested()
    try:
        _link(conn, status, outcome=outcome)
    except DBAPIError:
        savepoint.rollback()
        return False
    savepoint.rollback()
    return True


def test_vendor_neutral_and_idempotent_sql():
    module = load_revision_module(REVISION)
    assert not re.search(r"clerk|stripe", module.__doc__ + module.UPGRADE_SQL, re.IGNORECASE)
    assert "DROP CONSTRAINT IF EXISTS" in module.UPGRADE_SQL
    assert "CREATE INDEX" not in module.UPGRADE_SQL


def test_the_guard_trigger_literals_match_the_mutable_column_constants():
    module = load_revision_module(REVISION)
    for sql, mutable in (
        (module.UPGRADE_SQL, module.MUTABLE_V525),
        (module.DOWNGRADE_SQL, module.MUTABLE_V453),
    ):
        assert sql.count(f"audit_row_guard('{mutable}', '{module.NULLS}')") == 2
    assert "removed_at" in module.MUTABLE_V525 and "removed_at" not in module.MUTABLE_V453


def test_the_value_lists_are_frozen_in_the_revision_not_read_from_the_enum():
    """A released revision must not change when the enum grows."""
    module = load_revision_module(REVISION)
    assert "'open', 'counter_notice', 'upheld', 'released', 'removed'" in module.UPGRADE_SQL
    assert "'open', 'counter_notice', 'upheld', 'released')" in module.DOWNGRADE_SQL


def test_a_migrated_database_accepts_removed_and_requires_its_outcome_time(db_session):
    conn = db_session.connection()
    assert "removed" in _definition(conn, STATUS_CHECK)
    assert "removed" in _definition(conn, OUTCOME_CHECK)
    assert _accepts(conn, "removed", outcome=True)
    assert not _accepts(conn, "removed", outcome=False), "a removal needs its outcome time"
    assert not _accepts(conn, "erased"), "the status list is still closed"


def test_the_removal_time_is_a_nullable_timestamp_column_the_model_declares(db_session):
    conn = db_session.connection()
    row = conn.execute(
        text(
            "SELECT is_nullable, data_type FROM information_schema.columns "
            "WHERE table_name = 'takedown_notice_file' AND column_name = 'removed_at'"
        )
    ).one()
    assert tuple(row) == ("YES", "timestamp with time zone")
    from app.models.takedown import TakedownNoticeFile

    assert "removed_at" in {c.name for c in TakedownNoticeFile.__table__.columns}


def test_the_model_checks_equal_the_database_checks(db_session):
    from sqlalchemy import CheckConstraint
    from sqlalchemy import Table

    from app.models.takedown import TakedownNoticeFile

    table = cast(Table, TakedownNoticeFile.__table__)
    declared = {c.name: str(c.sqltext) for c in table.constraints if isinstance(c, CheckConstraint)}
    assert "'removed'" in declared[STATUS_CHECK]
    assert "'removed'" in declared[OUTCOME_CHECK]


def test_downgrade_then_upgrade_twice_toggles_what_the_database_accepts(ddl_session):
    module = load_revision_module(REVISION)
    conn = ddl_session.connection()

    conn.execute(text(module.DOWNGRADE_SQL))
    assert not _accepts(conn, "removed")
    assert _accepts(conn, "upheld")
    assert not conn.execute(
        text(
            "SELECT 1 FROM information_schema.columns WHERE table_name = 'takedown_notice_file' "
            "AND column_name = 'removed_at'"
        )
    ).scalar()

    conn.execute(text(module.UPGRADE_SQL))
    conn.execute(text(module.UPGRADE_SQL))

    assert _accepts(conn, "removed")
    assert _accepts(conn, "released")
    assert conn.execute(
        text(
            "SELECT 1 FROM information_schema.columns WHERE table_name = 'takedown_notice_file' "
            "AND column_name = 'removed_at'"
        )
    ).scalar()


def test_the_downgrade_refuses_while_a_removed_row_exists_and_changes_nothing(ddl_session):
    module = load_revision_module(REVISION)
    conn = ddl_session.connection()
    _link(conn, "removed", outcome=True)

    savepoint = conn.begin_nested()
    with pytest.raises(DBAPIError, match="removed"):
        conn.execute(text(module.DOWNGRADE_SQL))
    savepoint.rollback()

    assert "removed" in _definition(conn, STATUS_CHECK)
    assert (
        conn.execute(
            text("SELECT count(*) FROM takedown_notice_file WHERE status = 'removed'")
        ).scalar_one()
        == 1
    )


def test_detection_arm_returns_v525_or_later_on_current_schema(db_session):
    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


def test_detection_keys_on_the_widened_status_check(ddl_session):
    from app.db.migrations import _detect_schema_version

    module = load_revision_module(REVISION)
    conn = ddl_session.connection()
    tables = inspect(conn).get_table_names()
    assert_detected_at_or_after(conn, tables, REVISION)
    conn.execute(text(module.DOWNGRADE_SQL))
    # Without ``removed`` in the status check the schema is the previous revision's.
    assert _detect_schema_version(conn, tables) == DOWN_REVISION
