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

from sqlalchemy import and_
from sqlalchemy import exists
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy import update
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.core.enums import TakedownLinkStatus
from app.models.media import MediaFile
from app.models.organization import Organization
from app.models.takedown import TakedownNotice
from app.models.takedown import TakedownNoticeFile
from app.models.takedown import TakedownNotification
from app.models.user import User

#: The statuses of a link still in force: exactly the predicate of the partial index
#: ``ix_takedown_notice_file_live``, so a read for them is served by it.
LINKS_IN_FORCE = (
    TakedownLinkStatus.OPEN.value,
    TakedownLinkStatus.COUNTER_NOTICE.value,
    TakedownLinkStatus.UPHELD.value,
)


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
    """Every link of ``file_id`` still in force: open, contested or upheld (a file may carry several)."""
    return list(
        db.scalars(
            select(TakedownNoticeFile)
            .where(
                TakedownNoticeFile.file_id == file_id,
                TakedownNoticeFile.status.in_(LINKS_IN_FORCE),
            )
            .order_by(TakedownNoticeFile.id)
        )
    )


def close_links_as_removed(
    db: Session, file_id: int, *, when: datetime, note: str | None
) -> list[uuid_pkg.UUID]:
    """Close every in-force link of ``file_id`` as ``removed`` in one statement (no commit).

    "In force" is read here, in the statement, not from a list captured earlier: a link recorded
    while the file was being destroyed is closed with the rest, and a link a release already closed
    is left alone. The upheld decision's ``outcome_at`` and ``outcome_note`` are kept (an undecided
    link gets ``when`` and ``note``, its CHECK needs an outcome time); ``removed_at`` is the
    removal. Returns the closed links' uuids, oldest first. Rows already loaded in the session are
    not updated in place; the caller commits next.
    """
    values: dict[str, object] = {
        "status": TakedownLinkStatus.REMOVED.value,
        "removed_at": when,
        "outcome_at": func.coalesce(TakedownNoticeFile.outcome_at, when),
    }
    if note:
        values["outcome_note"] = func.coalesce(TakedownNoticeFile.outcome_note, note[:2000])
    closed = db.scalars(
        update(TakedownNoticeFile)
        .where(
            TakedownNoticeFile.file_id == file_id,
            # Exactly the predicate of the partial index ``ix_takedown_notice_file_live``.
            TakedownNoticeFile.status.in_(LINKS_IN_FORCE),
        )
        .values(**values)
        .returning(TakedownNoticeFile.uuid)
        .execution_options(synchronize_session=False)
    )
    return sorted(closed)


def upheld_takedown_pred() -> ColumnElement[bool]:
    """``MediaFile`` is quarantined and one of its links is ``upheld``: what a removal needs.

    Handed to ``purge_media_file`` as ``eligible``, which asks it under the file's row lock
    before the stores are touched and again before the row delete, so a release that lands in
    between stops the destroy. The EXISTS is served by ``ix_takedown_notice_file_live``.
    """
    return and_(
        MediaFile.is_quarantined.is_(True),
        exists().where(
            TakedownNoticeFile.file_id == MediaFile.id,
            TakedownNoticeFile.status == TakedownLinkStatus.UPHELD.value,
        ),
    )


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
