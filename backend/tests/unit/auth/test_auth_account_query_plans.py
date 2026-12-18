"""Plans and results of the sign-in and provisioning statements of ``app.auth`` (BE-9c.2).

Each repository function of ``auth/account_queries.py``, ``auth/password_history_queries.py`` and
the uuid-keyed session reads of ``auth/refresh_token_queries.py`` runs under
``explain_last(..., forced=True)`` (``tests/app_plan.py``): a plan that still scans a named table
sequentially has no usable index. Results are asserted beside the plans so a plan of the wrong
statement cannot pass. Needs Postgres.
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest
from app_plan import assert_no_seq_scan
from app_plan import capture
from app_plan import explain_last
from sqlalchemy import text

from app.auth import account_queries as aq
from app.auth import password_history_queries as phq
from app.auth import refresh_token_queries as rq
from app.models.password_history import PasswordHistory
from app.models.refresh_token import RefreshToken

pytestmark = pytest.mark.unit

IDENTIFIERS = ("ldap_uid", "oidc_subject", "saml_subject", "pki_subject_dn", "external_id")


@pytest.mark.parametrize("column", ["id", *IDENTIFIERS])
def test_an_account_is_found_by_each_identifier_through_an_index(db_session, normal_user, column):
    db = db_session
    value = normal_user.id if column == "id" else f"{column}-{uuid_pkg.uuid4().hex}"
    if column != "id":
        setattr(normal_user, column, value)
        db.flush()

    assert aq.find_user_by_column(db, column, value) is normal_user
    other = -1 if column == "id" else f"absent-{uuid_pkg.uuid4().hex}"
    assert aq.find_user_by_column(db, column, other) is None
    plan = explain_last(db, lambda: aq.find_user_by_column(db, column, value), forced=True)
    assert_no_seq_scan(plan, "user")


def test_the_auth_type_read_is_a_primary_key_lookup(db_session, normal_user):
    db = db_session
    assert aq.auth_type_of(db, normal_user.id) == normal_user.auth_type
    assert aq.auth_type_of(db, -1) is None
    assert_no_seq_scan(
        explain_last(db, lambda: aq.auth_type_of(db, normal_user.id), forced=True), "user"
    )


def test_the_constraint_definition_is_read_from_the_catalog(db_session):
    db = db_session
    definition = aq.constraint_definition(db, "ck_user_auth_type_valid")
    assert definition is not None and "'local'" in definition
    assert aq.constraint_definition(db, "ck_no_such_constraint") is None
    explain_last(db, lambda: aq.constraint_definition(db, "ck_user_auth_type_valid"), forced=True)


def test_an_upgraded_hash_is_written_by_primary_key(db_session, normal_user):
    db = db_session
    conn = db.connection()
    at = datetime.now(UTC)

    statements = capture(db, lambda: aq.store_password_hash(conn, normal_user.id, "h-new", at))

    assert len(statements) == 1
    stored = conn.execute(
        text('SELECT hashed_password FROM "user" WHERE id = :i'), {"i": normal_user.id}
    ).scalar_one()
    assert stored == "h-new"
    plan = explain_last(
        db, lambda: aq.store_password_hash(conn, normal_user.id, "h-2", at), forced=True
    )
    assert_no_seq_scan(plan, "user")


def _history(db, user_id: int, n: int) -> list[int]:
    start = datetime.now(UTC) - timedelta(days=n)
    rows = [
        PasswordHistory(user_id=user_id, password_hash=f"h{i}", created_at=start + timedelta(i))
        for i in range(n)
    ]
    db.add_all(rows)
    db.flush()
    return [r.id for r in reversed(rows)]


def test_password_history_is_read_newest_first_and_pruned_by_user(db_session, normal_user):
    db = db_session
    newest_first = _history(db, normal_user.id, 5)

    assert [r.id for r in phq.recent_entries(db, normal_user.id, 3)] == newest_first[:3]
    assert phq.recent_ids(db, normal_user.id, 3) == newest_first[:3]
    assert phq.delete_all_but(db, normal_user.id, newest_first[:3]) == 2
    assert phq.recent_ids(db, normal_user.id, 10) == newest_first[:3]
    # explain_last runs the call before explaining it, so the delete is explained last.
    for call in (
        lambda: phq.recent_entries(db, normal_user.id, 3),
        lambda: phq.recent_ids(db, normal_user.id, 3),
        lambda: phq.delete_all_but(db, normal_user.id, newest_first[:3]),
    ):
        assert_no_seq_scan(explain_last(db, call, forced=True), "password_history")


def _session(db, user_id: int, *, revoked: bool, expires_in: timedelta) -> RefreshToken:
    now = datetime.now(UTC)
    token = RefreshToken(
        user_id=user_id,
        jti=uuid_pkg.uuid4().hex,
        token_hash=uuid_pkg.uuid4().hex,
        expires_at=now + expires_in,
        revoked_at=now if revoked else None,
    )
    db.add(token)
    db.flush()
    return token


def test_the_revocation_fallback_finds_a_users_sessions_by_uuid(db_session, normal_user):
    db = db_session
    user_uuid = str(normal_user.uuid)
    now = datetime.now(UTC)

    assert rq.any_session_of_user_uuid(db, user_uuid) is None
    spent = _session(db, normal_user.id, revoked=True, expires_in=timedelta(days=1))
    assert rq.any_session_of_user_uuid(db, user_uuid) is spent
    assert rq.live_session_of_user_uuid(db, user_uuid, now) is None
    _session(db, normal_user.id, revoked=False, expires_in=timedelta(seconds=-5))
    assert rq.live_session_of_user_uuid(db, user_uuid, now) is None  # expired
    live = _session(db, normal_user.id, revoked=False, expires_in=timedelta(days=1))
    assert rq.live_session_of_user_uuid(db, user_uuid, now) is live

    for call in (
        lambda: rq.any_session_of_user_uuid(db, user_uuid),
        lambda: rq.live_session_of_user_uuid(db, user_uuid, now),
    ):
        assert_no_seq_scan(explain_last(db, call, forced=True), ["user", "refresh_token"])
