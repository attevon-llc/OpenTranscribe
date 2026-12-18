"""v502 migration + detection-arm consistency (account emails lower-cased, audit D9).

Like ``test_v496_migration_consistency`` this EXECUTES the revision's own functions: up, a second
up (the startup runner can re-run a revision), then down and up again. It runs on the module's
own database clone (``ddl_session``), because seeding two accounts that differ only in case
needs the case-insensitive unique index dropped first; everything is rolled back.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest
from sqlalchemy import inspect
from sqlalchemy import text

from tests.unit.support._migration_detection import assert_detected_at_or_after
from tests.unit.support._migration_detection import assert_follows_with_single_head
from tests.unit.support._migration_detection import load_revision_module

REVISION = "v502_lowercase_user_emails"
DOWN_REVISION = "v501_drop_redundant_media_file_indexes"


def test_revision_chain_has_one_head():
    assert_follows_with_single_head(REVISION, DOWN_REVISION)


def test_the_record_key_is_the_one_the_application_names():
    from app.core.constants.auth import EMAIL_CASE_RECORD_KEY

    assert load_revision_module(REVISION).RECORD_KEY == EMAIL_CASE_RECORD_KEY


def test_vendor_neutral_and_no_ddl():
    module = load_revision_module(REVISION)
    source = module.__doc__ + module.LOWER_USERS_SQL + module.LOWER_INVITATIONS_SQL
    assert not re.search(r"clerk|stripe", source, re.IGNORECASE)
    assert not re.search(r"\b(CREATE|DROP|ALTER)\b", module.LOWER_USERS_SQL, re.IGNORECASE)


def test_the_revision_normalises_like_the_application():
    """``lower(btrim(email))`` in SQL is ``normalize_identity_email`` in Python (ASCII)."""
    from app.utils.identity_email import normalize_identity_email

    module = load_revision_module(REVISION)
    assert "lower(btrim(u.email))" in module.LOWER_USERS_SQL
    assert normalize_identity_email("  Ann.Lee@Example.ORG ") == "ann.lee@example.org"


def _user(session, email: str) -> int:
    from app.models.user import User

    row = User(email=email, full_name="v502", hashed_password="x", role="user")
    session.add(row)
    session.flush()
    return int(row.id)


def _email(conn, user_id: int) -> str:
    value: str = conn.execute(
        text('SELECT email FROM "user" WHERE id = :i'), {"i": user_id}
    ).scalar_one()
    return value


def _invite(session, email: str, *, inviter: int, used: bool) -> int:
    from app.models.invitation import UserInvitation

    now = datetime.now(UTC)
    row = UserInvitation(
        email=email,
        token_hash=uuid.uuid4().hex,
        expires_at=now + timedelta(days=1),
        used_at=now if used else None,
        created_by_id=inviter,
    )
    session.add(row)
    session.flush()
    return int(row.id)


@pytest.fixture
def no_lower_email_index(ddl_session):
    conn = ddl_session.connection()
    conn.execute(text("DROP INDEX IF EXISTS uq_user_lower_email"))
    return conn


def test_upgrade_lowers_unique_addresses_keeps_twins_and_records_them(
    ddl_session, no_lower_email_index
):
    module = load_revision_module(REVISION)
    conn = no_lower_email_index
    tag = uuid.uuid4().hex[:8]
    conn.execute(text("DELETE FROM system_settings WHERE key = :k"), {"k": module.RECORD_KEY})
    solo = _user(ddl_session, f"Solo.{tag}@Example.org")
    spaced = _user(ddl_session, f" Spaced.{tag}@example.org ")
    already = _user(ddl_session, f"lower.{tag}@example.org")
    twin_a = _user(ddl_session, f"Twin.{tag}@Example.org")
    twin_b = _user(ddl_session, f"twin.{tag}@example.org")
    pending = _invite(ddl_session, f"Invitee.{tag}@Example.org", inviter=already, used=False)
    used = _invite(ddl_session, f"Used.{tag}@Example.org", inviter=already, used=True)

    record = module.lower_and_record(conn)

    assert _email(conn, solo) == f"solo.{tag}@example.org"
    assert _email(conn, spaced) == f"spaced.{tag}@example.org"
    assert _email(conn, already) == f"lower.{tag}@example.org"
    assert _email(conn, twin_a) == f"Twin.{tag}@Example.org", "a twin is never renamed"
    assert _email(conn, twin_b) == f"twin.{tag}@example.org"
    invitation_email = "SELECT email FROM user_invitation WHERE id = :i"
    assert conn.execute(text(invitation_email), {"i": pending}).scalar_one() == (
        f"invitee.{tag}@example.org"
    )
    assert conn.execute(text(invitation_email), {"i": used}).scalar_one() == (
        f"Used.{tag}@Example.org"
    ), "a used invitation is history"
    assert [twin_a, twin_b] in record["collisions"]
    assert record["lowered"] >= 2 and record["invitations_lowered"] >= 1
    stored = conn.execute(
        text("SELECT value FROM system_settings WHERE key = :k"), {"k": module.RECORD_KEY}
    ).scalar_one()
    assert json.loads(stored) == record
    assert "@" not in stored, "the record holds ids and counts, never an address"

    assert module.lower_and_record(conn) == {}, "a re-run changes nothing"


def test_the_runner_keeps_the_plain_index_while_twins_exist(ddl_session, no_lower_email_index):
    from app.db import lookup_indexes

    conn = no_lower_email_index
    tag = uuid.uuid4().hex[:8]
    _user(ddl_session, f"Pair.{tag}@Example.org")
    _user(ddl_session, f"pair.{tag}@example.org")

    groups, accounts = lookup_indexes.email_case_collisions(conn)

    assert groups >= 1 and accounts >= 2


def test_round_trip_downgrade_deletes_the_record_and_upgrade_writes_it_again(
    ddl_session, no_lower_email_index
):
    module = load_revision_module(REVISION)
    conn = no_lower_email_index
    conn.execute(text("DELETE FROM system_settings WHERE key = :k"), {"k": module.RECORD_KEY})
    module.lower_and_record(conn)

    conn.execute(text(module.DELETE_RECORD_SQL), {"key": module.RECORD_KEY})
    assert conn.execute(text(module.RECORD_EXISTS_SQL), {"key": module.RECORD_KEY}).first() is None

    assert module.lower_and_record(conn)["revision"] == REVISION


def _index_exists(conn, name: str) -> bool:
    return (
        conn.execute(text("SELECT 1 FROM pg_indexes WHERE indexname = :n"), {"n": name}).first()
        is not None
    )


def test_the_runner_indexes_the_downgrade_drops_are_the_ones_the_runner_builds():
    from app.db import lookup_indexes

    module = load_revision_module(REVISION)
    assert set(module.RUNNER_INDEXES) == {
        lookup_indexes.USER_LOWER_EMAIL_UNIQUE.name,
        lookup_indexes.USER_LOWER_EMAIL.name,
    }


@pytest.mark.parametrize("index", ["uq_user_lower_email", "ix_user_lower_email"])
def test_downgrade_drops_the_runner_built_index_and_the_record(
    ddl_session, no_lower_email_index, index
):
    """A downgraded database carries neither the record nor an index only v502 introduced."""
    module = load_revision_module(REVISION)
    conn = no_lower_email_index
    conn.execute(text("DROP INDEX IF EXISTS ix_user_lower_email"))
    unique = "UNIQUE" if index.startswith("uq_") else ""
    conn.execute(text(f'CREATE {unique} INDEX {index} ON "user" ((lower(email)))'))
    conn.execute(text("DELETE FROM system_settings WHERE key = :k"), {"k": module.RECORD_KEY})
    module.lower_and_record(conn)
    assert _index_exists(conn, index)

    module.drop_record_and_indexes(conn)

    assert not _index_exists(conn, index)
    assert conn.execute(text(module.RECORD_EXISTS_SQL), {"key": module.RECORD_KEY}).first() is None
    module.drop_record_and_indexes(conn)  # idempotent: nothing left to drop


def test_the_migration_and_the_runner_group_a_whitespace_twin_as_one_address(
    ddl_session, no_lower_email_index
):
    """``lower(btrim(email))`` everywhere: the migration leaves the pair, the runner counts it."""
    from app.db import lookup_indexes

    module = load_revision_module(REVISION)
    conn = no_lower_email_index
    tag = uuid.uuid4().hex[:8]
    conn.execute(text("DELETE FROM system_settings WHERE key = :k"), {"k": module.RECORD_KEY})
    padded = _user(ddl_session, f" Pad.{tag}@example.org")
    clean = _user(ddl_session, f"pad.{tag}@example.org")

    record = module.lower_and_record(conn)

    assert [padded, clean] in record["collisions"]
    assert _email(conn, padded) == f" Pad.{tag}@example.org", "a twin is never renamed"
    groups, accounts = lookup_indexes.email_case_collisions(conn)
    assert groups >= 1 and accounts >= 2


def test_detection_arm_returns_v502_or_later_on_current_schema(db_session):
    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


@pytest.mark.parametrize("record_present", [True, False])
def test_detection_keys_on_the_record_row(db_session, record_present):
    from app.db.migrations import _detect_schema_version

    module = load_revision_module(REVISION)
    conn = db_session.connection()
    try:
        if record_present:
            conn.execute(
                text(
                    "INSERT INTO system_settings (key, value) VALUES (:k, '{}') "
                    "ON CONFLICT (key) DO NOTHING"
                ),
                {"k": module.RECORD_KEY},
            )
        else:
            conn.execute(
                text("DELETE FROM system_settings WHERE key = :k"), {"k": module.RECORD_KEY}
            )
        # v503's marker row would make the ladder answer one revision higher.
        conn.execute(text("DELETE FROM system_settings WHERE key = 'settings.registry_seed_check'"))
        detected = _detect_schema_version(conn, inspect(conn).get_table_names())
    finally:
        db_session.rollback()

    assert (detected == REVISION) is record_present
