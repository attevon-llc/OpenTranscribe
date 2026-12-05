"""SQL behind service tokens and service accounts (issue #1393). None of these commit.

Every function names the index it relies on; ``tests/unit/test_service_token_query_plans.py``
reads the plans. The service decides the unit of work.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import func
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.core.constants import SERVICE_TOKEN_LAST_USED_RESOLUTION_SECONDS
from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.service_token import ServiceToken
from app.models.user import User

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
            .where(MediaFile.deleted_at.is_(None))
        ).scalar_one()
    )
