"""Account lookups and listings used by the user, admin and auth routers.

Every function takes the request's ``Session`` and plain arguments, and none commits: the
caller keeps the transaction boundary it had when these queries lived in the router.
Lookups by identity email live in ``app.auth.identity_email_queries`` (case-insensitive, one
rule for every login and provisioning path).
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement
from sqlalchemy import exists
from sqlalchemy import func
from sqlalchemy import or_
from sqlalchemy.orm import Query
from sqlalchemy.orm import Session

from app.core.auth_types import AUTH_TYPE_SERVICE
from app.core.role_names import ROLE_SUPER_ADMIN
from app.db.keyset import Keyset
from app.db.keyset import split_page
from app.models.organization import OrganizationMembership
from app.models.user import User
from app.utils.sql_like import escape_like


def get_user_by_uuid(db: Session, user_uuid: UUID | str) -> User | None:
    """The account with this public UUID, or ``None``."""
    return db.query(User).filter(User.uuid == user_uuid).first()


def get_user_by_id(db: Session, user_id: int) -> User | None:
    """The account with this primary key, or ``None``."""
    return db.query(User).filter(User.id == user_id).first()


def get_users_by_uuids(db: Session, user_uuids: Collection[str]) -> list[User]:
    """Every account whose public UUID is in ``user_uuids``."""
    return db.query(User).filter(User.uuid.in_(user_uuids)).all()


def get_email_by_user_id(db: Session, user_ids: Collection[int]) -> dict[int, str]:
    """``{user.id: user.email}`` for the given primary keys (only those that exist)."""
    rows = db.query(User.id, User.email).filter(User.id.in_(user_ids)).all()
    return {row.id: row.email for row in rows}


def get_first_super_admin(db: Session) -> User | None:
    """The lowest-id ``super_admin`` account, or ``None``."""
    return db.query(User).filter(User.role == ROLE_SUPER_ADMIN).order_by(User.id).first()


def find_other_user_by_column(
    db: Session, column_name: str, value: str, exclude_user_id: int
) -> User | None:
    """Another account whose ``column_name`` equals ``value`` (identifier-conflict check)."""
    return (
        db.query(User)
        .filter(getattr(User, column_name) == value)
        .filter(User.id != exclude_user_id)
        .first()
    )


#: Accounts by primary key (the plain admin list and the filtered search).
USER_ID_KEYSET = Keyset([User.id])

#: Accounts by case-insensitive full name, then id. The name is read back from the row (the
#: ``name_key`` column), not recomputed in Python, so the cursor holds exactly what the SQL
#: sorted on. ``full_name`` is nullable and PostgreSQL sorts NULLs last in an ascending order;
#: ``ix_user_lower_full_name_id`` is built in this order.
USER_NAME_KEY = func.lower(User.full_name).label("name_key")
USER_NAME_KEYSET = Keyset([USER_NAME_KEY, User.id], ["asc", "asc"], ["last", None])

#: The approval queue, oldest first (a work queue), ``id`` as the tie-break.
APPROVAL_QUEUE_KEYSET = Keyset([User.created_at, User.id])


def _users_page(
    query: Any, keyset: Keyset, cursor: str | None, limit: int
) -> tuple[list[Any], str | None]:
    """``query`` restricted to the rows after ``cursor`` in ``keyset`` order: a page and the next cursor."""
    values = keyset.parse(cursor)
    if values is not None:
        query = query.filter(keyset.predicate(values))
    rows = query.order_by(*keyset.order_by()).limit(limit + 1).all()
    return split_page(rows, limit, keyset)


def list_users_by_name(
    db: Session, cursor: str | None, limit: int, *, text_query: str | None = None
) -> tuple[list[User], str | None]:
    """A keyset page of accounts ordered by case-insensitive full name, then id.

    The id makes the order total: two accounts with one name could otherwise swap between two
    page requests and one of them be shown twice and the other never. ``text_query`` keeps the
    accounts whose name or email contains it (:func:`user_text_matches`, trigram-indexed).

    Raises:
        InvalidCursorError: ``cursor`` is not an account-name cursor (the API answers 422).
    """
    values = USER_NAME_KEYSET.parse(cursor)
    query = db.query(User, USER_NAME_KEY)
    if text_query:
        query = query.filter(user_text_matches(text_query))
    if values is not None:
        query = query.filter(USER_NAME_KEYSET.predicate(values))
    rows = query.order_by(*USER_NAME_KEYSET.order_by()).limit(limit + 1).all()
    page, next_cursor = split_page(
        rows, limit, USER_NAME_KEYSET, values=lambda r: (r.name_key, r.User.id)
    )
    return [r.User for r in page], next_cursor


def list_users_by_approval_status(
    db: Session, approval_status: str, cursor: str | None, limit: int
) -> tuple[list[User], str | None]:
    """A keyset page of accounts in ``approval_status``, oldest first (a work queue)."""
    query = db.query(User).filter(User.approval_status == approval_status)
    return _users_page(query, APPROVAL_QUEUE_KEYSET, cursor, limit)


def user_text_matches(text_query: str) -> ColumnElement[bool]:
    """Case-insensitive substring match on the email or the full name, LIKE wildcards literal.

    Plain ``ILIKE`` on each column, so the trigram indexes of ``app/db/trigram_indexes.py``
    (``gin_trgm_ops`` on ``email`` and on ``full_name``) serve it as one bitmap-OR; a lowered or
    concatenated column would not.
    """
    pattern = f"%{escape_like(text_query)}%"
    return or_(User.email.ilike(pattern, escape="\\"), User.full_name.ilike(pattern, escape="\\"))


def search_directory(
    db: Session,
    *,
    text_query: str,
    caller_user_id: int,
    org_id: int | None,
    is_org_context: bool,
    limit: int = 20,
) -> list[User]:
    """Active accounts matching ``text_query`` in the caller's tenant, excluding the caller.

    In org context only members of ``org_id`` are candidates; in personal scope only
    accounts with no org membership are. The tenant gate is a correlated EXISTS rather
    than a join so a multi-membership account cannot duplicate rows.
    """
    caller_org_member = exists().where(
        OrganizationMembership.user_id == User.id,
        OrganizationMembership.organization_id == org_id,
    )
    any_org_member = exists().where(OrganizationMembership.user_id == User.id)
    tenant_gate = caller_org_member if is_org_context else ~any_org_member
    return (
        db.query(User)
        .filter(
            User.id != caller_user_id,
            User.is_active.is_(True),
            # Issue #1393: a service account is never offered as a share or group target.
            User.auth_type != AUTH_TYPE_SERVICE,
            tenant_gate,
            user_text_matches(text_query),
        )
        .order_by(User.full_name, User.email, User.id)
        .limit(limit)
        .all()
    )


def search_users_paginated(
    db: Session,
    *,
    text_query: str | None,
    role: str | None,
    auth_type: str | None,
    is_active: bool | None,
    cursor: str | None,
    limit: int,
) -> tuple[list[Any], str | None]:
    """A keyset page of accounts for the admin user search, by id; every filter is optional.

    Raises:
        InvalidCursorError: ``cursor`` is not an account-list cursor (the API answers 422).
    """
    q = db.query(User)
    if text_query:
        q = q.filter(user_text_matches(text_query))
    if role:
        q = q.filter(User.role == role)
    if auth_type:
        q = q.filter(User.auth_type == auth_type)
    if is_active is not None:
        q = q.filter(User.is_active == is_active)
    return _users_page(q, USER_ID_KEYSET, cursor, limit)


def lock_active_super_admin_ids(db: Session) -> list[int]:
    """Ids of every active ``super_admin``, in id order, row-locked until the transaction ends."""
    rows = (
        db.query(User.id)
        .filter(User.role == ROLE_SUPER_ADMIN, User.is_active.is_(True))
        .order_by(User.id)
        .with_for_update()
        .all()
    )
    return [int(row[0]) for row in rows]


def _inactive_users(db: Session, cutoff: datetime) -> Query[User]:
    return db.query(User).filter(
        User.is_active.is_(True),
        User.last_login_at.isnot(None),
        User.last_login_at < cutoff,
    )


def count_inactive_users(db: Session, cutoff: datetime) -> int:
    """How many active accounts last logged in before ``cutoff`` (never-logged-in excluded)."""
    return _inactive_users(db, cutoff).count()


def oldest_inactive_users(db: Session, cutoff: datetime, limit: int) -> list[User]:
    """The ``limit`` active accounts idle longest since before ``cutoff``, oldest login first."""
    return (
        _inactive_users(db, cutoff)
        .order_by(User.last_login_at.asc(), User.id.asc())
        .limit(limit)
        .all()
    )


def count_user_accounts(db: Session, expired_filter: ColumnElement[bool]) -> Any:
    """One row with ``total``, ``active`` and ``pwd_expired`` account counts."""
    return db.query(
        func.count().label("total"),
        func.count().filter(User.is_active.is_(True)).label("active"),
        func.count().filter(expired_filter).label("pwd_expired"),
    ).one()
