"""The actions the admin user table offers per row (``services.accounts.admin_row_actions``).

These rules used to be copied into the frontend (``lib/users/rowPermissions.ts``) and pinned
there; the server now sends them as ``allowed_actions`` and the cases moved here with them.
Each case is a gate a route enforces; the routes stay the authority.
"""

from __future__ import annotations

import pytest

from app.models.user import User
from app.services.accounts.admin_row_actions import allowed_row_actions

pytestmark = pytest.mark.unit

ADMIN = User(id=1, role="admin")
SUPER = User(id=1, role="super_admin")


def target(**over: object) -> User:
    fields = {
        "id": 2,
        "role": "user",
        "auth_type": "local",
        "allow_local_fallback": False,
        "is_active": True,
    }
    # An unsaved row: the rules read only these columns.
    return User(**(fields | over))


def test_the_viewers_own_row_offers_nothing():
    assert allowed_row_actions(SUPER, target(id=1)) == []


def test_a_super_admin_gets_every_action_on_a_local_account_but_the_fallback_toggle():
    assert allowed_row_actions(SUPER, target()) == [
        "change_role",
        "reset_password",
        "lock",
        "force_logout",
        "reset_mfa",
        "link_identity",
        "edit_expiration",
        "delete",
    ]


def test_a_plain_admin_gets_only_the_admin_tier_actions():
    assert allowed_row_actions(ADMIN, target()) == [
        "reset_password",
        "lock",
        "force_logout",
        "edit_expiration",
        "delete",
    ]


def test_a_plain_admin_on_a_super_admin_row_is_offered_nothing():
    assert allowed_row_actions(ADMIN, target(role="super_admin")) == []


def test_a_super_admin_on_a_super_admin_row_may_do_all_but_link_an_identity():
    actions = allowed_row_actions(SUPER, target(role="super_admin"))
    assert "link_identity" not in actions
    assert actions == [
        "change_role",
        "reset_password",
        "lock",
        "force_logout",
        "reset_mfa",
        "edit_expiration",
        "delete",
    ]


def test_lock_is_not_offered_on_an_inactive_account():
    assert "lock" not in allowed_row_actions(SUPER, target(is_active=False))


@pytest.mark.parametrize(
    ("auth_type", "fallback", "offered"),
    [
        ("oidc", False, True),
        ("pki", False, True),
        ("local", False, False),
        ("ldap", False, False),
        ("saml", False, False),
        # Turning the flag off is always accepted, so a stale "on" stays switchable off.
        ("ldap", True, True),
        ("saml", True, True),
    ],
)
def test_the_local_fallback_toggle(auth_type, fallback, offered):
    row = target(auth_type=auth_type, allow_local_fallback=fallback)
    assert ("toggle_local_fallback" in allowed_row_actions(SUPER, row)) is offered
    assert "toggle_local_fallback" not in allowed_row_actions(ADMIN, row)


@pytest.mark.parametrize(
    ("auth_type", "fallback", "offered"),
    [
        ("local", False, True),
        ("oidc", True, True),
        ("pki", True, True),
        ("oidc", False, False),
        ("ldap", True, False),
        ("saml", True, False),
    ],
)
def test_password_reset_follows_local_password_allowed(auth_type, fallback, offered):
    row = target(auth_type=auth_type, allow_local_fallback=fallback)
    assert ("reset_password" in allowed_row_actions(SUPER, row)) is offered


def test_password_reset_also_needs_authority_over_the_target():
    row = target(auth_type="oidc", allow_local_fallback=True, role="super_admin")
    assert "reset_password" not in allowed_row_actions(ADMIN, row)


def test_a_service_account_has_no_password_mfa_role_or_identity_action():
    actions = allowed_row_actions(SUPER, target(auth_type="service"))
    assert {"change_role", "reset_password", "reset_mfa", "link_identity"}.isdisjoint(actions)
    assert {"lock", "delete", "edit_expiration"} <= set(actions)
