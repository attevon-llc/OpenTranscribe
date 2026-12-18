"""An address registered in mixed case signs in, resets and is refused a second account (D9).

Before the fix registration stored ``Mixed@example.com`` (``EmailStr`` lowers only the domain)
while login lower-cased what was typed and compared it exactly, so the account could never sign
in, and ``MIXED@example.com`` could register a second one. The legacy-row tests insert an
address in mixed case directly, as an upgraded database that v502 could not lower would hold
it, and prove every lookup still finds it. Needs Postgres (savepoint-isolated ``db_session``).
"""

from __future__ import annotations

import uuid

import pytest

from app.core.security import get_password_hash
from app.models.user import User
from app.services.auth.invitations import create_invitation
from app.services.auth.password_reset import request_password_reset

STRONG_PASSWORD = "Str0ng-Passw0rd!9xQ"  # test fixture, not a credential


def _login(client, email: str, password: str):
    return client.post(
        "/api/auth/token",
        data={"username": email, "password": password},
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )


def _mixed() -> str:
    return f"Mixed.{uuid.uuid4().hex[:10]}@Example.com"


@pytest.fixture
def legacy_account(db_session) -> User:
    """An account whose stored address is NOT lower case (pre-v502 data)."""
    user = User(
        email=_mixed(),
        full_name="Legacy Case",
        hashed_password=get_password_hash(STRONG_PASSWORD),
        role="user",
        auth_type="local",
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


@pytest.mark.usefixtures("open_registration")
def test_a_mixed_case_registration_signs_in_typed_either_way(client):
    typed = _mixed()

    registered = client.post(
        "/api/auth/register",
        json={"email": typed, "full_name": "Mixed Case", "password": STRONG_PASSWORD},
    )

    assert registered.status_code == 200, registered.json()
    assert registered.json()["email"] == typed.lower()
    assert _login(client, typed.lower(), STRONG_PASSWORD).status_code == 200
    assert _login(client, typed, STRONG_PASSWORD).status_code == 200


@pytest.mark.usefixtures("open_registration")
def test_the_same_address_in_another_case_cannot_register_again(client):
    typed = _mixed()
    first = client.post(
        "/api/auth/register",
        json={"email": typed, "full_name": "First", "password": STRONG_PASSWORD},
    )
    assert first.status_code == 200, first.json()

    second = client.post(
        "/api/auth/register",
        json={"email": typed.upper(), "full_name": "Second", "password": STRONG_PASSWORD},
    )

    assert second.status_code == 400
    assert second.json()["detail"] == "Email already registered"


def test_a_legacy_mixed_case_account_signs_in_typed_either_way(client, legacy_account):
    stored = str(legacy_account.email)

    assert _login(client, stored.lower(), STRONG_PASSWORD).status_code == 200
    assert _login(client, stored, STRONG_PASSWORD).status_code == 200
    assert _login(client, f"  {stored.upper()} ", STRONG_PASSWORD).status_code == 200


def test_a_password_reset_finds_the_account_whatever_the_case(
    db_session, legacy_account, auth_mail_dispatches
):
    request_password_reset(db_session, str(legacy_account.email).lower(), "203.0.113.9")
    request_password_reset(db_session, str(legacy_account.email).upper(), "203.0.113.9")

    assert [args[0] for _, args, _ in auth_mail_dispatches] == [legacy_account.id] * 2


def test_an_invitation_to_a_registered_address_in_another_case_is_refused(
    db_session, legacy_account, admin_user
):
    invitation, error = create_invitation(
        db_session,
        email=str(legacy_account.email).lower(),
        full_name=None,
        role="user",
        auth_type="local",
        expires_in_hours=24,
        created_by=admin_user,
        ip_address="203.0.113.9",
    )

    assert invitation is None
    assert error == "That email address already has an account."
