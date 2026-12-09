"""v498 migration + detection-arm consistency (the voiceprint consent record, issue #1132).

The idempotency and downgrade checks run the revision's real SQL in a PRIVATE scratch database
(precedent: ``test_v493_migration_consistency.py``), so no DDL touches the shared suite database;
each takes the suite DDL lock EXCLUSIVE. The guard's behaviour is ``test_consent_record_guard.py``.
"""

from __future__ import annotations

import re
from typing import cast

from sqlalchemy import Table
from sqlalchemy import inspect
from sqlalchemy import text

from app.db.base import engine as shared_engine
from tests.db_locks import acquire_ddl_lock_exclusive
from tests.unit._migration_detection import assert_detected_at_or_after
from tests.unit._migration_detection import assert_follows_with_single_head
from tests.unit._migration_detection import assert_foreign_keys_lead_an_index
from tests.unit._migration_detection import assert_sql_creates_what_the_table_declares
from tests.unit._migration_detection import load_revision_module
from tests.unit._migration_detection import scratch_connection

REVISION = "v498_add_voiceprint_consent_record"
DOWN_REVISION = "v497_seed_search_chunk_settings"

#: The parents the revision references, reduced to their keys, plus v453's guard functions.
PARENTS_SQL = """
CREATE TABLE "user" (id SERIAL PRIMARY KEY);
CREATE TABLE organization (id SERIAL PRIMARY KEY);
CREATE TABLE media_file (id SERIAL PRIMARY KEY);
CREATE TABLE speaker_profile (id SERIAL PRIMARY KEY);
CREATE TABLE system_settings (key VARCHAR PRIMARY KEY, value TEXT);
"""


def scratch_parents_sql() -> str:
    """``PARENTS_SQL`` plus v453's ``audit_maintenance_allowed``, which the guard calls."""
    functions: str = load_revision_module("v453_audit_row_immutability").FUNCTIONS_SQL
    return PARENTS_SQL + functions


# --- no database -----------------------------------------------------------------------------


def test_revision_chain_has_one_head():
    assert_follows_with_single_head(REVISION, DOWN_REVISION)


def test_vendor_neutral():
    module = load_revision_module(REVISION)
    assert not re.search(r"clerk|stripe", module.__doc__ + module.UPGRADE_SQL, re.IGNORECASE)


def test_the_frozen_value_sets_equal_the_model_and_the_checks():
    from app.models import voiceprint_consent_record as model

    module = load_revision_module(REVISION)
    for name, column in (
        ("SUBJECT_KINDS", "subject_kind"),
        ("ACTIONS", "action"),
        ("PURPOSES", "purpose"),
        ("LAWFUL_BASES", "lawful_basis"),
        ("METHODS", "method"),
    ):
        frozen = getattr(module, name)
        assert frozen == getattr(model, name), name
        check = re.search(rf"CHECK \(\s*{column} IN \(([^)]*)\)\)", module.TABLE_SQL)
        assert check is not None, column
        assert tuple(re.findall(r"'(\w+)'", check.group(1))) == frozen, column
    assert module.PROFILE_CONSENT_STATES == model.PROFILE_CONSENT_STATES


def test_the_switch_and_the_retention_key_are_the_ones_the_app_uses():
    from app.core.privacy_defaults import PRIVACY_CONSENT_RECORD_RETENTION_DAYS_KEY
    from app.models.voiceprint_consent_record import RETENTION_SWEEP_SWITCH

    module = load_revision_module(REVISION)
    assert module.SWEEP_SWITCH == RETENTION_SWEEP_SWITCH
    assert f"current_setting('{RETENTION_SWEEP_SWITCH}', true)" in module.GUARD_SQL
    assert module.RETENTION_SETTING_KEY == PRIVACY_CONSENT_RECORD_RETENTION_DAYS_KEY
    assert f"key = '{PRIVACY_CONSENT_RECORD_RETENTION_DAYS_KEY}'" in module.GUARD_SQL


def test_the_sql_creates_every_object_the_model_declares_and_fks_are_indexed():
    from app.models.voiceprint_consent_record import VoiceprintConsentRecord

    module = load_revision_module(REVISION)
    table = cast(Table, VoiceprintConsentRecord.__table__)
    assert_sql_creates_what_the_table_declares(module.TABLE_SQL, table)
    assert_foreign_keys_lead_an_index(table)
    for name in (
        "ck_speaker_profile_consent_state",
        "fk_speaker_profile_consent_record",
        "ix_speaker_profile_consent_record_id",
        "ix_speaker_profile_consent_state_id",
    ):
        assert name in module.PROFILE_SQL
    # The detection marker is created last.
    assert module.UPGRADE_SQL.rstrip().endswith(
        "VALIDATE CONSTRAINT ck_speaker_profile_consent_state;"
    )


# --- the migrated suite database -------------------------------------------------------------


def test_detection_arm_returns_v498_or_later_on_current_schema(db_session):
    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


def test_the_live_schema_matches_the_models(db_session):
    from app.db.base import Base

    insp = inspect(db_session.connection())
    live = {c["name"] for c in insp.get_columns("voiceprint_consent_record")}
    assert live == set(Base.metadata.tables["voiceprint_consent_record"].columns.keys())
    profile = {c["name"]: c for c in insp.get_columns("speaker_profile")}
    assert profile["consent_state"]["nullable"] is False
    assert profile["consent_record_id"]["nullable"] is True
    assert profile["restricted_at"]["nullable"] is True
    rules = {
        fk["constrained_columns"][0]: fk["options"].get("ondelete")
        for fk in insp.get_foreign_keys("voiceprint_consent_record")
    }
    assert rules == {
        "organization_id": "SET NULL",
        "media_file_id": "SET NULL",
        "speaker_profile_id": "SET NULL",
        "recorded_by_user_id": "SET NULL",
    }


# --- private scratch database: idempotent upgrade, downgrade ---------------------------------


def test_the_upgrade_is_idempotent_and_the_downgrade_removes_everything():
    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v498") as conn:
            conn.execute(text(scratch_parents_sql()))
            conn.execute(text("INSERT INTO speaker_profile DEFAULT VALUES"))
            conn.execute(text(module.UPGRADE_SQL))
            conn.execute(text(module.UPGRADE_SQL))
            assert conn.execute(text("SELECT consent_state FROM speaker_profile")).scalar() == (
                "unspecified"
            )
            triggers = set(
                conn.execute(
                    text(
                        "SELECT tgname FROM pg_trigger WHERE NOT tgisinternal "
                        "AND tgrelid = 'voiceprint_consent_record'::regclass"
                    )
                ).scalars()
            )
            assert triggers == {
                "trg_voiceprint_consent_record_guard",
                "trg_audit_guard_truncate_voiceprint_consent_record",
            }
            conn.execute(text(module.DOWNGRADE_SQL))
            conn.execute(text(module.DOWNGRADE_SQL))
            assert "voiceprint_consent_record" not in inspect(conn).get_table_names()
            cols = {c["name"] for c in inspect(conn).get_columns("speaker_profile")}
            assert not cols & {"consent_state", "consent_record_id", "restricted_at"}
            assert not conn.execute(
                text("SELECT to_regprocedure('voiceprint_consent_record_guard()')")
            ).scalar()


def test_the_downgrade_refusal_counts_the_records():
    module = load_revision_module(REVISION)
    assert module.REFUSAL_QUERY == "SELECT count(*) FROM voiceprint_consent_record"
