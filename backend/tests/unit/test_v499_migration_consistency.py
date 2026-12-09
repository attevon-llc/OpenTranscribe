"""v499 migration + detection-arm consistency (request log and export jobs, issue #1132).

The scratch-database checks replay the revision's real SQL (on top of v498's) in a PRIVATE
database; each takes the suite DDL lock EXCLUSIVE in its body.
"""

from __future__ import annotations

import re
import uuid
from typing import cast

import pytest
from sqlalchemy import Table
from sqlalchemy import inspect
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.db.base import engine as shared_engine
from tests.db_locks import acquire_ddl_lock_exclusive
from tests.unit._migration_detection import assert_detected_at_or_after
from tests.unit._migration_detection import assert_follows_with_single_head
from tests.unit._migration_detection import assert_foreign_keys_lead_an_index
from tests.unit._migration_detection import assert_sql_creates_what_the_table_declares
from tests.unit._migration_detection import load_revision_module
from tests.unit._migration_detection import scratch_connection
from tests.unit.test_v498_migration_consistency import REVISION as V498
from tests.unit.test_v498_migration_consistency import scratch_parents_sql

REVISION = "v499_add_data_subject_request_and_export"
DOWN_REVISION = V498


def _scratch_sql() -> str:
    v498: str = load_revision_module(V498).UPGRADE_SQL
    return scratch_parents_sql() + "CREATE TABLE erasure_ledger (id SERIAL PRIMARY KEY);" + v498


# --- no database -----------------------------------------------------------------------------


def test_revision_chain_has_one_head():
    assert_follows_with_single_head(REVISION, DOWN_REVISION)


def test_vendor_neutral():
    module = load_revision_module(REVISION)
    assert not re.search(r"clerk|stripe", module.__doc__ + module.UPGRADE_SQL, re.IGNORECASE)


def test_the_frozen_value_sets_equal_the_models():
    from app.models import data_subject_request as dsr
    from app.models import privacy_export as export

    module = load_revision_module(REVISION)
    assert module.EXPORT_SCOPES == export.EXPORT_SCOPES
    assert module.EXPORT_STATUSES == export.EXPORT_STATUSES
    for name in ("DSR_KINDS", "DSR_STATUSES", "DSR_CHANNELS", "DSR_OUTCOMES"):
        assert getattr(module, name) == getattr(dsr, name), name
    assert f"'{module.ERASED_PROFILE_REFERENCE}'" in module.DSR_SQL


def test_the_sql_creates_every_object_the_models_declare_and_fks_are_indexed():
    from app.models.data_subject_request import DataSubjectRequest
    from app.models.privacy_export import PrivacyExport

    module = load_revision_module(REVISION)
    for model, sql in ((PrivacyExport, module.EXPORT_SQL), (DataSubjectRequest, module.DSR_SQL)):
        table = cast(Table, model.__table__)
        assert_sql_creates_what_the_table_declares(sql, table)
        assert_foreign_keys_lead_an_index(table)
    assert module.UPGRADE_SQL.rstrip().endswith("END $$;")
    assert module.UPGRADE_SQL.rfind("ck_dsr_extension") > module.UPGRADE_SQL.rfind("CREATE TRIGGER")


# --- the migrated suite database -------------------------------------------------------------


def test_detection_arm_returns_v499_or_later_on_current_schema(db_session):
    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


def test_the_live_tables_match_the_models(db_session):
    from app.db.base import Base

    insp = inspect(db_session.connection())
    for table in ("privacy_export", "data_subject_request"):
        live = {c["name"] for c in insp.get_columns(table)}
        assert live == set(Base.metadata.tables[table].columns.keys()), table
    rules = {
        fk["constrained_columns"][0]: fk["options"].get("ondelete")
        for fk in insp.get_foreign_keys("privacy_export")
    }
    assert rules["user_id"] == "CASCADE"
    assert rules["speaker_profile_id"] == "SET NULL"


# --- private scratch database ----------------------------------------------------------------


def _dsr(conn, **fields) -> int:
    values = {
        "uuid": uuid.uuid4(),
        "kind": "export",
        "channel": "self_service",
        "subject_user_id": None,
        "subject_user_uuid": None,
        "subject_reference": None,
        "speaker_profile_id": None,
        "message": None,
        **fields,
    }
    new_id: int = conn.execute(
        text(
            "INSERT INTO data_subject_request (uuid, kind, channel, subject_user_id, "
            "subject_user_uuid, subject_reference, speaker_profile_id, message, due_at) VALUES "
            "(:uuid, :kind, :channel, :subject_user_id, :subject_user_uuid, :subject_reference, "
            ":speaker_profile_id, :message, now() + interval '30 days') RETURNING id"
        ),
        values,
    ).scalar_one()
    return new_id


def test_upgrade_is_idempotent_and_the_log_survives_its_subject_without_their_words():
    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v499") as conn:
            conn.execute(text(_scratch_sql()))
            conn.execute(text(module.UPGRADE_SQL))
            conn.execute(text(module.UPGRADE_SQL))
            user = conn.execute(text('INSERT INTO "user" DEFAULT VALUES RETURNING id')).scalar()
            profile = conn.execute(
                text("INSERT INTO speaker_profile DEFAULT VALUES RETURNING id")
            ).scalar()
            subject_uuid = uuid.uuid4()
            mine = _dsr(
                conn,
                subject_user_id=user,
                subject_user_uuid=subject_uuid,
                message="please send my data",
                subject_reference="ticket 9",
            )
            about_profile = _dsr(conn, kind="erasure", speaker_profile_id=profile)
            conn.execute(text('DELETE FROM "user" WHERE id = :u'), {"u": user})
            conn.execute(text("DELETE FROM speaker_profile WHERE id = :p"), {"p": profile})
            row = conn.execute(
                text(
                    "SELECT subject_user_id, subject_user_uuid, message, subject_reference "
                    "FROM data_subject_request WHERE id = :i"
                ),
                {"i": mine},
            ).one()
            assert (row.subject_user_id, row.message, row.subject_reference) == (None, None, None)
            assert row.subject_user_uuid == subject_uuid
            assert conn.execute(
                text("SELECT subject_reference FROM data_subject_request WHERE id = :i"),
                {"i": about_profile},
            ).scalar() == (module.ERASED_PROFILE_REFERENCE)
            conn.execute(text(module.DOWNGRADE_SQL))
            conn.execute(text(module.DOWNGRADE_SQL))
            tables = set(inspect(conn).get_table_names())
            assert not tables & {"data_subject_request", "privacy_export"}


def test_the_checks_hold_the_request_and_export_invariants():
    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v499") as conn:
            conn.execute(text(_scratch_sql()))
            conn.execute(text(module.UPGRADE_SQL))
            user = conn.execute(text('INSERT INTO "user" DEFAULT VALUES RETURNING id')).scalar()
            for bad in (
                {"subject_reference": None},  # no subject at all while open
                {"subject_user_id": user, "subject_reference": "x"},  # an id without its uuid
                {"subject_reference": "x", "kind": "gossip"},
            ):
                with pytest.raises(IntegrityError), conn.begin_nested():
                    _dsr(conn, **bad)
            rid = _dsr(conn, subject_reference="walk-in request")
            for statement in (
                "UPDATE data_subject_request SET status = 'completed'",  # closed, no completed_at
                "UPDATE data_subject_request SET extended_due_at = now()",  # no reason
            ):
                with pytest.raises(IntegrityError), conn.begin_nested():
                    conn.execute(text(statement))
            conn.execute(
                text(
                    "UPDATE data_subject_request SET status = 'completed', completed_at = now(), "
                    "outcome = 'fulfilled' WHERE id = :i"
                ),
                {"i": rid},
            )

            insert_export = text(
                "INSERT INTO privacy_export (uuid, user_id, scope) VALUES (:u, :user, 'account')"
            )
            conn.execute(insert_export, {"u": uuid.uuid4(), "user": user})
            with pytest.raises(IntegrityError), conn.begin_nested():
                conn.execute(insert_export, {"u": uuid.uuid4(), "user": user})  # one active
            conn.execute(text("UPDATE privacy_export SET status = 'failed'"))
            conn.execute(insert_export, {"u": uuid.uuid4(), "user": user})
            with pytest.raises(IntegrityError), conn.begin_nested():
                conn.execute(
                    text("UPDATE privacy_export SET status = 'ready' WHERE status = 'pending'")
                )
