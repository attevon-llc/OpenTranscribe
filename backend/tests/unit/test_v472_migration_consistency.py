"""v472 migration + detection-arm consistency (``audit_outbox.line_written``).

The idempotency and downgrade checks run the revision's real SQL in a PRIVATE scratch database
(precedent: ``test_v471_migration_consistency.py``); each takes the suite DDL lock EXCLUSIVE.
"""

from __future__ import annotations

from sqlalchemy import inspect
from sqlalchemy import text

from app.db.base import engine as shared_engine
from app.models.audit_outbox import AuditOutbox
from tests.db_locks import acquire_ddl_lock_exclusive
from tests.unit._migration_detection import assert_follows_with_single_head
from tests.unit._migration_detection import load_revision_module
from tests.unit._migration_detection import scratch_connection

REVISION = "v472_add_audit_outbox_line_written"
DOWN_REVISION = "v471_add_owner_since"

_OUTBOX_V459 = (
    "CREATE TABLE audit_outbox (id BIGSERIAL PRIMARY KEY, event_uuid UUID NOT NULL, "
    "event_type VARCHAR(100) NOT NULL, payload JSONB NOT NULL, "
    "status VARCHAR(16) NOT NULL DEFAULT 'pending');"
)


def test_revision_chain_has_one_head():
    assert_follows_with_single_head(REVISION, DOWN_REVISION)


def test_the_model_declares_the_column_the_revision_adds():
    column = AuditOutbox.__table__.columns["line_written"]
    assert column.nullable is False
    assert str(column.server_default.arg) == "false"


def test_detection_arm_returns_v472_or_later_on_current_schema(db_session):
    from tests.unit._migration_detection import assert_detected_at_or_after

    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


def test_upgrade_is_idempotent_and_an_existing_row_reads_false():
    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v472") as conn:
            conn.execute(text(_OUTBOX_V459))
            conn.execute(
                text(
                    "INSERT INTO audit_outbox (event_uuid, event_type, payload) "
                    "VALUES (gen_random_uuid(), 'auth.logout', '{}'::jsonb)"
                )
            )
            conn.execute(text(module.UPGRADE_SQL))
            conn.execute(text(module.UPGRADE_SQL))

            col = {c["name"]: c for c in inspect(conn).get_columns("audit_outbox")}["line_written"]
            assert col["nullable"] is False
            assert [
                tuple(r) for r in conn.execute(text("SELECT line_written FROM audit_outbox"))
            ] == [(False,)]


def test_the_downgrade_drops_the_column_and_is_repeatable():
    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v472") as conn:
            conn.execute(text(_OUTBOX_V459))
            conn.execute(text(module.UPGRADE_SQL))
            conn.execute(text(module.DOWNGRADE_SQL))
            conn.execute(text(module.DOWNGRADE_SQL))

            assert "line_written" not in {
                c["name"] for c in inspect(conn).get_columns("audit_outbox")
            }
