"""Candidate selection for the directory-sync pass. Does not commit."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.auth_types import AUTH_TYPE_LDAP
from app.core.role_names import ROLE_SUPER_ADMIN
from app.models.user import User


def active_ldap_users_below_super_admin(db: Session) -> list[User]:
    """Active LDAP accounts below super_admin, in id order (stable cap ordering)."""
    return (
        db.query(User)
        .filter(
            User.auth_type == AUTH_TYPE_LDAP,
            User.is_active.is_(True),
            User.role != ROLE_SUPER_ADMIN,
        )
        .order_by(User.id)
        .all()
    )
