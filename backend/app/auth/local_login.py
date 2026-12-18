"""The ORM half of a local password sign-in: find the account, apply the rule, check the hash.

It lived in ``app.core.security``, which may not import ``app.models`` or ``app.auth`` (the
layers contract in ``pyproject.toml``); the account read is
``identity_email_queries.find_user_by_identity_email`` and the hashing stays in
``app.core.security``.
"""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy.orm import Session

from app.auth.identity_email_queries import find_user_by_identity_email
from app.auth.utils import local_password_allowed
from app.core.security import verify_password
from app.models.user import User


def authenticate_user(
    db: Session,
    email: str,
    password: str,
    *,
    before_hash: Callable[[User], None] | None = None,
) -> User | None:
    """Authenticate a local account by email and password; the account, or ``None``.

    ``before_hash`` runs with the user row loaded and before the password hash is computed:
    the login path passes ``session_utils.end_read_transaction`` so no pooled connection is
    held across PBKDF2 (the slowest step of a login).

    LDAP accounts cannot authenticate here; they use LDAP authentication.

    The address is matched the way ``app.auth.direct_auth`` matches it, through the one
    identity-email rule (``app.utils.identity_email``: ``lower(email)`` equals the normalised
    address). Login tries the raw-SQL path first and falls back here, and the two once
    disagreed (issue #431); both also lower-cased only the INPUT, so an account stored as
    ``Mixed@Example.com`` could never log in on either (audit D9).

    Args:
        db: The request's session.
        email: The address as typed.
        password: The password as typed.
        before_hash: Called with the loaded account before the hash is checked.
    """
    user = find_user_by_identity_email(db, email)
    if not user:
        return None

    # One definition of the rule, shared with the raw-SQL path in app.auth.direct_auth. This
    # check used to be inlined WITHOUT the LDAP hard-block that direct_auth had, so an LDAP
    # account with allow_local_fallback set reached the password comparison below.
    allowed, _reason = local_password_allowed(
        str(user.auth_type), bool(getattr(user, "allow_local_fallback", False))
    )
    if not allowed:
        return None

    # Empty password hash means user cannot authenticate locally
    if not user.hashed_password:
        return None

    if before_hash is not None:
        before_hash(user)
    if not verify_password(password, str(user.hashed_password)):
        return None
    return user
