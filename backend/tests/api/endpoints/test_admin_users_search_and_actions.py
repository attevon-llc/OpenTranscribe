"""``GET /api/admin/users``: ``q`` searches the directory, ``allowed_actions`` per row.

``q`` replaces the table's client-side filter, which only saw the pages it had loaded;
``allowed_actions`` replaces the table's copy of the row gates
(``services.accounts.admin_row_actions``, whose rules are unit-tested beside it).
"""

from __future__ import annotations

import uuid

from fastapi import status

from app.models.user import User

USERS = "/api/admin/users"


def _account(db_session, full_name: str, **over) -> User:
    user = User(
        email=over.pop("email", f"{uuid.uuid4().hex[:10]}@example.com"),
        full_name=full_name,
        hashed_password="x",
        role=over.pop("role", "user"),
        is_active=True,
        is_superuser=over.pop("is_superuser", False),
        auth_type=over.pop("auth_type", "local"),
        **over,
    )
    db_session.add(user)
    db_session.commit()
    return user


def _rows(client, headers, **params) -> dict[str, dict]:
    response = client.get(USERS, headers=headers, params={"limit": 1000, **params})
    assert response.status_code == status.HTTP_200_OK, response.text
    return {row["uuid"]: row for row in response.json()["items"]}


def test_each_row_carries_the_viewers_allowed_actions(
    client, admin_token_headers, admin_user, db_session
):
    plain = _account(db_session, "Allowed Plain")
    root = _account(db_session, "Allowed Root", role="super_admin", is_superuser=True)

    rows = _rows(client, admin_token_headers)

    assert rows[str(plain.uuid)]["allowed_actions"] == [
        "reset_password",
        "lock",
        "force_logout",
        "edit_expiration",
        "delete",
    ]
    # A plain admin is refused every flagged action on a super_admin, and its own row.
    assert rows[str(root.uuid)]["allowed_actions"] == []
    assert rows[str(admin_user.uuid)]["allowed_actions"] == []


def test_a_super_admin_viewer_gets_the_super_admin_actions(
    client, super_admin_token_headers, db_session
):
    plain = _account(db_session, "Allowed For Root", auth_type="oidc")

    actions = _rows(client, super_admin_token_headers)[str(plain.uuid)]["allowed_actions"]

    assert actions == [
        "change_role",
        "toggle_local_fallback",
        "lock",
        "force_logout",
        "reset_mfa",
        "link_identity",
        "edit_expiration",
        "delete",
    ]


def test_q_keeps_the_accounts_whose_name_or_email_matches(client, admin_token_headers, db_session):
    tag = uuid.uuid4().hex[:8]
    by_name = _account(db_session, f"Zelda {tag} Quill")
    by_email = _account(db_session, "Someone Else", email=f"{tag}.mail@example.com")
    _account(db_session, "Not Matching")

    rows = _rows(client, admin_token_headers, q=tag.upper())

    assert set(rows) == {str(by_name.uuid), str(by_email.uuid)}


def test_a_blank_q_is_the_whole_list(client, admin_token_headers, admin_user):
    assert str(admin_user.uuid) in _rows(client, admin_token_headers, q="  ")


def test_q_wildcards_are_literal(client, admin_token_headers, db_session):
    """``%`` is a character to find, not a LIKE wildcard that matches every account."""
    _account(db_session, "Percent Free")
    rows = _rows(client, admin_token_headers, q="%")
    assert all("%" in (r["full_name"] or "") + r["email"] for r in rows.values())


def test_an_overlong_q_is_422(client, admin_token_headers):
    response = client.get(USERS, headers=admin_token_headers, params={"q": "x" * 201})
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
