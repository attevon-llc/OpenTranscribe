"""SQL behind service tokens and service accounts (issue #1393). None of these commit.

Every function names the index it relies on; ``tests/unit/accounts/test_service_token_query_plans.py``
reads the plans. The service decides the unit of work.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import and_
from sqlalchemy import func
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.core.auth_types import AUTH_TYPE_SERVICE
from app.core.constants.accounts import SERVICE_TOKEN_LAST_USED_RESOLUTION_SECONDS
from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.service_token import ServiceToken
from app.models.user import User
from app.services.files.file_availability import available_pred

#: Statuses a submitted file holds until it stops using a worker slot.
IN_FLIGHT_STATUSES: tuple[str, ...] = (
    FileStatus.PENDING.value,
    FileStatus.QUEUED.value,
    FileStatus.DOWNLOADING.value,
    FileStatus.PROCESSING.value,
    FileStatus.CANCELLING.value,
)


def get_token_with_owner(db: Session, token_uuid: UUID) -> tuple[ServiceToken, User] | None:
    """The token with this public id and its owning account, in one statement.

    Index: ``uq_service_token_uuid`` then ``user_pkey``.
    """
    row = db.execute(
        select(ServiceToken, User)
        .join(User, User.id == ServiceToken.owner_user_id)
        .where(ServiceToken.uuid == token_uuid)
    ).first()
    if row is None:
        return None
    return row[0], row[1]


def touch_last_used(db: Session, token_id: int) -> None:
    """Stamp ``last_used_at`` at most once per resolution window (a HOT update).

    Index: ``service_token_pkey``. ``last_used_at`` is unindexed on purpose.
    """
    window = func.make_interval(0, 0, 0, 0, 0, 0, SERVICE_TOKEN_LAST_USED_RESOLUTION_SECONDS)
    db.execute(
        update(ServiceToken)
        .where(ServiceToken.id == token_id)
        .where(
            or_(
                ServiceToken.last_used_at.is_(None),
                ServiceToken.last_used_at < func.now() - window,
            )
        )
        .values(last_used_at=func.now())
    )


def count_in_flight_files(db: Session, owner_id: int) -> int:
    """Files the account submitted that still hold (or wait for) a worker slot.

    Index: ``idx_media_file_user_status_upload (user_id, status, upload_time DESC)`` (v100).
    """
    return int(
        db.execute(
            select(func.count())
            .select_from(MediaFile)
            .where(MediaFile.user_id == owner_id)
            .where(MediaFile.status.in_(IN_FLIGHT_STATUSES))
            .where(available_pred())
        ).scalar_one()
    )


@dataclass(frozen=True)
class TokenSummary:
    """Per-account roll-up shown beside each service account."""

    active_count: int
    last_used_at: datetime | None


def add_service_account(db: Session, account: User) -> User:
    """Stage a new service account row and flush it so its id and uuid exist."""
    db.add(account)
    db.flush()
    return account


def get_service_account(db: Session, account_uuid: UUID) -> User | None:
    """The service account with this public id; a person's UUID answers ``None``.

    Index: ``user_uuid`` unique index.
    """
    return db.execute(
        select(User).where(User.uuid == account_uuid).where(User.auth_type == AUTH_TYPE_SERVICE)
    ).scalar_one_or_none()


@dataclass(frozen=True)
class ServiceAccountRow:
    """The columns a service-account list page serves."""

    id: int
    uuid: UUID
    full_name: str | None
    is_active: bool
    created_at: datetime | None


def list_service_accounts(
    db: Session, *, before_uuid: UUID | None, limit: int
) -> list[ServiceAccountRow]:
    """One keyset page (``uuid DESC``) of service accounts, selecting only what is shown.

    Index: ``ix_user_service_account_uuid`` (partial, ``WHERE auth_type = 'service'``).
    """
    stmt = (
        select(User.id, User.uuid, User.full_name, User.is_active, User.created_at)
        .where(User.auth_type == AUTH_TYPE_SERVICE)
        .order_by(User.uuid.desc())
        .limit(limit)
    )
    if before_uuid is not None:
        stmt = stmt.where(User.uuid < before_uuid)
    return [ServiceAccountRow(*row) for row in db.execute(stmt).all()]


def token_summaries_for_owners(db: Session, owner_ids: list[int]) -> dict[int, TokenSummary]:
    """Active-token count and last use for a page of accounts, in ONE grouped statement.

    Index: ``ix_service_token_owner_uuid`` (leading ``owner_user_id``).
    """
    if not owner_ids:
        return {}
    active = and_(ServiceToken.revoked_at.is_(None), ServiceToken.expires_at > func.now())
    rows = db.execute(
        select(
            ServiceToken.owner_user_id,
            func.count().filter(active),
            func.max(ServiceToken.last_used_at),
        )
        .where(ServiceToken.owner_user_id.in_(owner_ids))
        .group_by(ServiceToken.owner_user_id)
    ).all()
    return {owner: TokenSummary(int(count), last) for owner, count, last in rows}


def add_token(db: Session, token: ServiceToken) -> ServiceToken:
    """Stage a new token row and flush it so its id exists."""
    db.add(token)
    db.flush()
    return token


def list_tokens_for_owner(
    db: Session, owner_id: int, *, before_uuid: UUID | None, limit: int
) -> list[ServiceToken]:
    """One keyset page (``uuid DESC``) of an account's tokens.

    Index: ``ix_service_token_owner_uuid (owner_user_id, uuid DESC)``.
    """
    stmt = (
        select(ServiceToken)
        .where(ServiceToken.owner_user_id == owner_id)
        .order_by(ServiceToken.uuid.desc())
        .limit(limit)
    )
    if before_uuid is not None:
        stmt = stmt.where(ServiceToken.uuid < before_uuid)
    return list(db.execute(stmt).scalars().all())


def uuids_for_token_ids(db: Session, token_ids: list[int]) -> dict[int, UUID]:
    """Public ids of tokens named by ``replaced_by_id``, in one statement.

    Index: ``service_token_pkey``.
    """
    if not token_ids:
        return {}
    rows = db.execute(
        select(ServiceToken.id, ServiceToken.uuid).where(ServiceToken.id.in_(token_ids))
    ).all()
    return {row[0]: row[1] for row in rows}


def get_token_for_owner(
    db: Session, owner_id: int, token_uuid: UUID, *, for_update: bool
) -> ServiceToken | None:
    """The token with this public id if it belongs to the account (row-locked on request).

    Index: ``uq_service_token_uuid``.
    """
    stmt = (
        select(ServiceToken)
        .where(ServiceToken.uuid == token_uuid)
        .where(ServiceToken.owner_user_id == owner_id)
    )
    if for_update:
        stmt = stmt.with_for_update()
    return db.execute(stmt).scalar_one_or_none()


def mark_revoked(db: Session, token_id: int, actor_id: int | None) -> None:
    """Revoke once; a revoked token is never touched again. Index: ``service_token_pkey``."""
    db.execute(
        update(ServiceToken)
        .where(ServiceToken.id == token_id)
        .where(ServiceToken.revoked_at.is_(None))
        .values(revoked_at=func.now(), revoked_by=actor_id)
    )


def shorten_expiry(db: Session, token_id: int, grace_hours: int) -> None:
    """End a rotated token's life after the grace period (never lengthens it).

    Index: ``service_token_pkey``.
    """
    grace_end = func.now() + func.make_interval(0, 0, 0, 0, grace_hours)
    db.execute(
        update(ServiceToken)
        .where(ServiceToken.id == token_id)
        .values(expires_at=func.least(ServiceToken.expires_at, grace_end))
    )


def set_replaced_by(db: Session, old_id: int, new_id: int) -> None:
    """Link a rotated token to its successor. Index: ``service_token_pkey``."""
    db.execute(update(ServiceToken).where(ServiceToken.id == old_id).values(replaced_by_id=new_id))
