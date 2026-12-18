"""Account reads and writes of the sign-in and provisioning paths that are not email lookups.

Directory, SSO and certificate provisioning find an account by the identifier their provider
asserts (``ldap_uid``, ``oidc_subject``, ``saml_subject``, ``pki_subject_dn``, ``external_id``);
the local password path reads an account by id and stores an upgraded hash. Every statement is
plan-tested (``tests/unit/auth/test_auth_account_query_plans.py``). The module lives in
``app.auth`` because ``app.auth`` may not import ``app.services`` (the layers contract in
``pyproject.toml``). None of these commit; the callers own the transaction. Lookups by identity
email are ``app.auth.identity_email_queries``.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from app.models.user import User


def find_user_by_column(db: Session, column_name: str, value: object) -> User | None:
    """The account whose ``column_name`` equals ``value``, or ``None``.

    Args:
        db: The request's session.
        column_name: A ``User`` attribute that identifies one account (``id``, ``ldap_uid``,
            ``oidc_subject``, ``saml_subject``, ``pki_subject_dn``, ``external_id``).
        value: The identifier the caller holds.
    """
    return db.query(User).filter(getattr(User, column_name) == value).first()


def auth_type_of(db: Session, user_id: int) -> str | None:
    """The ``auth_type`` of account ``user_id``; ``None`` when there is no such account."""
    return db.execute(select(User.auth_type).where(User.id == user_id)).scalar()


def constraint_definition(db: Session, name: str) -> str | None:
    """``pg_get_constraintdef`` of the constraint ``name``, or ``None`` when it does not exist."""
    return db.execute(
        text("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = :name"),
        {"name": name},
    ).scalar()


def store_password_hash(conn: Connection, user_id: int, new_hash: str, at: datetime) -> None:
    """Write ``new_hash`` as account ``user_id``'s password hash on ``conn``; no commit."""
    conn.execute(
        text('UPDATE "user" SET hashed_password = :h, updated_at = :t WHERE id = :i'),
        {"h": new_hash, "t": at, "i": user_id},
    )
