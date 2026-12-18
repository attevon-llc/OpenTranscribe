"""v461 migration + detection-arm consistency (a privacy purge's pending centroid work, #1334).

The idempotency and downgrade checks run the revision's real SQL in a PRIVATE scratch database
(precedent: ``test_v459_migration_consistency.py``), so no DDL touches the shared suite database; it
takes no lock, since its DDL runs only on the scratch database's own connections.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import inspect
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.unit.support._migration_scratch import load_revision
from tests.unit.support._migration_scratch import scratch_database

REVISION = "v461_add_privacy_purge_pending"
TABLE = "privacy_purge_pending"


def _insert(conn, *, task_id: str | None = None, scope: str = "{}", ids: str = "[]") -> None:
    conn.execute(
        text(
            "INSERT INTO privacy_purge_pending (task_id, scope, cluster_uuids) "
            "VALUES (:t, CAST(:s AS jsonb), CAST(:c AS jsonb))"
        ),
        {"t": task_id or str(uuid.uuid4()), "s": scope, "c": ids},
    )


# --- no database -----------------------------------------------------------------------------


# --- the migrated suite database -------------------------------------------------------------


def test_detection_arm_returns_v461_or_later_on_current_schema(db_session):
    from tests.unit.support._migration_detection import assert_detected_at_or_after

    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


def test_the_live_table_matches_the_model_and_names_no_one_by_foreign_key(db_session):
    from app.models.privacy_purge_pending import PrivacyPurgePending

    conn = db_session.connection()
    live = {c["name"] for c in inspect(conn).get_columns(TABLE)}
    assert live == set(PrivacyPurgePending.__table__.columns.keys())
    assert "ix_privacy_purge_pending_created_at" in {
        i["name"] for i in inspect(conn).get_indexes(TABLE)
    }
    # No foreign key: the row must outlive the task row until its documents are gone, and so it
    # is outside the erasure inventory's reach (it holds surrogate ids only).
    assert inspect(conn).get_foreign_keys(TABLE) == []


@pytest.mark.parametrize(
    ("scope", "ids"),
    [("{}", '{"a": 1}'), ("[]", "[]"), ("{}", '"one"')],
)
def test_the_check_refuses_a_list_that_is_not_an_array_or_a_scope_that_is_not_an_object(
    db_session, scope, ids
):
    conn = db_session.connection()
    with pytest.raises(IntegrityError, match="ck_privacy_purge_pending_array"), conn.begin_nested():
        _insert(conn, scope=scope, ids=ids)


def test_one_row_per_purge(db_session):
    conn = db_session.connection()
    task_id = str(uuid.uuid4())
    _insert(conn, task_id=task_id)
    with pytest.raises(IntegrityError), conn.begin_nested():
        _insert(conn, task_id=task_id)


# --- private scratch database: idempotent upgrade, downgrade ---------------------------------


def test_the_upgrade_is_idempotent_and_the_downgrade_removes_the_table():
    module = load_revision(REVISION)
    with scratch_database("v461") as scratch:
        with scratch.begin() as conn:
            conn.execute(text(module.UPGRADE_SQL))
            conn.execute(text(module.UPGRADE_SQL))
            constraints = {
                r[0]
                for r in conn.execute(
                    text(
                        "SELECT conname FROM pg_constraint "
                        "WHERE conrelid = 'privacy_purge_pending'::regclass"
                    )
                )
            }
            assert "ck_privacy_purge_pending_array" in constraints
            _insert(conn, ids='["x"]')
        with scratch.begin() as conn:
            conn.execute(text(module.DOWNGRADE_SQL))
            conn.execute(text(module.DOWNGRADE_SQL))
            assert TABLE not in inspect(conn).get_table_names()
