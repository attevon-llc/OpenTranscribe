"""Account lookups by identity email, the one place they are written (audit D9).

Every login, reset, verification, invitation and provisioning path resolves an address here,
so they all agree: ``lower(email)`` equals the normalised address, served by the expression
index on ``lower(email)`` (``app.db.lookup_indexes``). The rule itself is
``app.utils.identity_email``; read its docstring for why and for the order that picks one row
when legacy accounts differ only in case.
"""

from __future__ import annotations

from collections.abc import Collection

from sqlalchemy import Select
from sqlalchemy import func
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy.orm import Query
from sqlalchemy.orm import Session

from app.models.invitation import UserInvitation
from app.models.user import User
from app.utils.identity_email import identity_email_match
from app.utils.identity_email import identity_email_order
from app.utils.identity_email import normalize_identity_email


def find_user_by_identity_email(db: Session, email: str) -> User | None:
    """The account an address names, ignoring case, or ``None``.

    Args:
        db: The request's session.
        email: The address as typed or asserted.

    Returns:
        The lower-case account when legacy accounts differ only in case, else the oldest.
    """
    where, order_by = identity_email_match(User.email, User.id, email)
    return db.query(User).filter(where).order_by(*order_by).first()


def find_other_user_by_identity_email(db: Session, email: str, exclude_user_id: int) -> User | None:
    """Another account (not ``exclude_user_id``) whose address equals ``email`` ignoring case."""
    where, order_by = identity_email_match(User.email, User.id, email)
    return db.query(User).filter(where, User.id != exclude_user_id).order_by(*order_by).first()


def find_users_by_identity_emails(db: Session, emails: Collection[str]) -> dict[str, User]:
    """One account per address, keyed by the normalised address (one query for the batch).

    Where legacy accounts differ only in case, :func:`identity_email_order` picks one, the same
    order :func:`find_user_by_identity_email` applies to such an address.
    """
    keys = sorted({normalize_identity_email(e) for e in emails})
    if not keys:
        return {}
    rows = (
        db.query(User)
        .filter(func.lower(User.email).in_(keys))
        .order_by(*identity_email_order(User.email, User.id))
        .all()
    )
    found: dict[str, User] = {}
    for user in rows:
        found.setdefault(normalize_identity_email(str(user.email)), user)
    return found


def find_user_by_sign_in_name(db: Session, username: str) -> User | None:
    """The account a sign-in name resolves to: its email (ignoring case) or its LDAP uid.

    An email match wins over an LDAP uid match, then the identity-email order applies.
    """
    where, order_by = identity_email_match(User.email, User.id, username)
    return (
        db.query(User)
        .filter(or_(where, User.ldap_uid == username))
        .order_by(where.desc(), *order_by)
        .first()
    )


def open_invitations_for(db: Session, email: str) -> Query[UserInvitation]:
    """The unused, unrevoked invitations to an address (stored normalised, so compared exactly).

    ``user_invitation.email`` is written only through ``normalize_identity_email`` and v502
    lowered the older rows, so the plain ``idx_user_invitation_email`` index (v377) serves this.
    """
    return db.query(UserInvitation).filter(
        UserInvitation.email == normalize_identity_email(email),
        UserInvitation.used_at.is_(None),
        UserInvitation.revoked_at.is_(None),
    )


def login_row_statement(email: str) -> Select:
    """The direct-SQL login read: the columns ``app.auth.direct_auth`` unpacks, one row."""
    where, order_by = identity_email_match(User.email, User.id, email)
    return (
        select(
            User.id,
            User.email,
            User.hashed_password,
            User.full_name,
            User.role,
            User.is_active,
            User.is_superuser,
            User.auth_type,
            User.allow_local_fallback,
        )
        .where(where)
        .order_by(*order_by)
        .limit(1)
    )
