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
        email=f"{uuid.uuid4().hex[:10]}@example.com",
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
