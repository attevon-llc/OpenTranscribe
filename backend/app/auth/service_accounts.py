"""A service account can never become a person (issue #1393, design section 9).

A service account is a ``user`` row with ``auth_type = 'service'``: an integration that
authenticates only with its admin-issued service tokens. These predicates are what every
sign-in, linking and identity-edit path asks, so the rule has one home.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.auth_types import AUTH_TYPE_SERVICE
from app.core.exceptions import AuthenticationError
from app.core.exceptions import ConflictError
from app.models.user import User

ERROR_CODE_NOT_EDITABLE = "service_account_not_editable"

#: What ``PUT /users/{uuid}`` may change on a service account: its label and active flag.
SERVICE_ACCOUNT_EDITABLE_FIELDS = frozenset({"full_name", "is_active"})

#: RFC 6761 section 6.4: ``.invalid`` never resolves, and applications must not attempt
#: delivery. Service accounts carry ``service-<uuid hex>@service-account.invalid``.
_UNDELIVERABLE_SUFFIX = ".invalid"


def is_service_account(user: Any) -> bool:
    """Whether *user* (a ``User`` or a stand-in) is a service account."""
    return getattr(user, "auth_type", None) == AUTH_TYPE_SERVICE


def is_service_account_id(db: Session, user_id: int) -> bool:
    """Whether the account with this id is a service account (one primary-key read)."""
    auth_type = db.execute(select(User.auth_type).where(User.id == user_id)).scalar()
    return auth_type == AUTH_TYPE_SERVICE


def assert_interactive_account(user: Any) -> None:
    """Refuse to mint a session for a service account.

    Raises:
        AuthenticationError: 401; a service account has no session, only tokens.
    """
    if is_service_account(user):
        raise AuthenticationError("Could not validate credentials")


def refuse_service_account_target(user: Any) -> None:
    """Refuse an identity, credential, role or sharing action whose target is a service account.

    Raises:
        ConflictError: 409 ``service_account_not_editable``.
    """
    if is_service_account(user):
        raise ConflictError(
            {
                "code": ERROR_CODE_NOT_EDITABLE,
                "message": "This is a service account; it cannot be changed this way.",
            }
        )


def is_undeliverable_address(address: str) -> bool:
    """Whether *address* is in a reserved ``.invalid`` domain (never delivered)."""
    domain = address.rpartition("@")[2].strip().rstrip(".").lower()
    return domain == _UNDELIVERABLE_SUFFIX[1:] or domain.endswith(_UNDELIVERABLE_SUFFIX)
