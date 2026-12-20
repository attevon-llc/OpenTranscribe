"""The statements behind the takedown record's writes (issue #1254) and its quarantine probes.

Split from ``takedown_notice_queries`` (the read side, which imports the notice service) so the
write-side services can use these without an import cycle. Every function takes the session as
its first parameter and never commits.
"""

from __future__ import annotations

import uuid as uuid_pkg
from collections.abc import Collection
from collections.abc import Iterable
from datetime import datetime
from typing import Any
from typing import cast

from sqlalchemy import exists
from sqlalchemy import select
from sqlalchemy import update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from app.core.enums import TakedownLinkStatus
from app.models.media import MediaFile
from app.models.organization import Organization
from app.models.takedown import TakedownNotice
from app.models.takedown import TakedownNoticeFile
from app.models.takedown import TakedownNotification
from app.models.user import User


def notice_by_uuid(db: Session, notice_uuid: object) -> TakedownNotice | None:
    """The notice with this external uuid, or ``None``."""
    return db.scalars(select(TakedownNotice).where(TakedownNotice.uuid == notice_uuid)).first()


def link_of_notice_and_file(
    db: Session, notice_id: int, file_uuid: uuid_pkg.UUID
) -> TakedownNoticeFile | None:
    """The link between a notice and a file (by the file's uuid, which outlives the file)."""
    return db.scalars(
        select(TakedownNoticeFile).where(
            TakedownNoticeFile.notice_id == notice_id, TakedownNoticeFile.file_uuid == file_uuid
        )
    ).first()


def organization_uuid_by_id(db: Session, organization_id: int) -> uuid_pkg.UUID | None:
    """An organization's public uuid, or ``None``."""
    found: uuid_pkg.UUID | None = db.scalar(
        select(Organization.uuid).where(Organization.id == organization_id)
    )
    return found


def links_in_force_of_file(db: Session, file_id: int) -> list[TakedownNoticeFile]:
    """Every link of ``file_id`` that is not yet released (a file may carry several)."""
    return list(
        db.scalars(
            select(TakedownNoticeFile)
            .where(
                TakedownNoticeFile.file_id == file_id,
                TakedownNoticeFile.status != TakedownLinkStatus.RELEASED.value,
            )
            .order_by(TakedownNoticeFile.id)
        )
    )


def mark_links_removed(
    db: Session, link_ids: Collection[int], *, when: datetime, note: str | None
) -> int:
    """Close these links as ``removed`` in one statement (no commit); the rows touched.

    ``outcome_at`` is the removal time (the link's check requires one for ``removed``). An
    existing outcome note is kept unless ``note`` is given. Rows already loaded in the session
    are not updated in place; the caller commits next.
    """
    if not link_ids:
        return 0
    values: dict[str, object] = {"status": TakedownLinkStatus.REMOVED.value, "outcome_at": when}
    if note:
        values["outcome_note"] = note[:2000]
    # No session synchronisation: the caller commits next, which expires every loaded row.
    result = db.execute(
        update(TakedownNoticeFile)
        .where(TakedownNoticeFile.id.in_(list(link_ids)))
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    return int(cast(CursorResult[Any], result).rowcount or 0)


def lock_file_row(db: Session, file_id: int) -> MediaFile | None:
    """The file row, re-read from the database and locked ``FOR UPDATE`` (the row release locks)."""
    return db.scalars(
        select(MediaFile)
        .where(MediaFile.id == file_id)
        .execution_options(populate_existing=True)
        .with_for_update()
    ).first()


def lock_notice(db: Session, notice_id: int) -> None:
    """Take the notice's row lock, held until the caller's next commit."""
    db.execute(
        select(TakedownNotice.id).where(TakedownNotice.id == notice_id).with_for_update()
    ).one()


def delivery_rows(
    db: Session,
    link_ids: Collection[int],
    *,
    event: str,
    channel: str,
    owner_uuid: uuid_pkg.UUID,
) -> dict[int, TakedownNotification]:
    """The current delivery-log rows of these links for one event, channel and owner, by link id."""
    rows = db.scalars(
        select(TakedownNotification)
        .where(
            TakedownNotification.link_id.in_(list(link_ids)),
            TakedownNotification.event == event,
            TakedownNotification.channel == channel,
            TakedownNotification.recipient_user_uuid == owner_uuid,
        )
        .execution_options(populate_existing=True)
    )
    return {int(row.link_id): row for row in rows}


def active_recipients(
    db: Session, user_uuids: Iterable[uuid_pkg.UUID]
) -> dict[uuid_pkg.UUID, tuple[int, str | None]]:
    """``(id, email)`` of each active account among ``user_uuids``, by uuid."""
    return {
        u: (int(i), email)
        for u, i, email in db.execute(
            select(User.uuid, User.id, User.email).where(
                User.uuid.in_(list(user_uuids)), User.is_active.is_(True)
            )
        )
    }


def is_quarantined(db: Session, file_id: int) -> bool:
    """The file's committed ``is_quarantined`` (``False`` for a file that is gone)."""
    return bool(db.scalar(select(MediaFile.is_quarantined).where(MediaFile.id == file_id)))


def any_quarantined_among(db: Session, file_ids: Collection[int]) -> bool:
    """Whether any of ``file_ids`` is quarantined right now."""
    return bool(
        db.scalar(
            select(
                exists().where(MediaFile.id.in_(list(file_ids)), MediaFile.is_quarantined.is_(True))
            )
        )
    )
