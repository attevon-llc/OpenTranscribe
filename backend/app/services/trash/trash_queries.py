"""The trash list's keyset page (``GET /files/trash``); who may see which rows is ``trash_access``.

Newest deletion first, ``id`` as the tie-break. ``deleted_at`` is declared NOT NULL to the keyset
although the column is nullable: every row of ``trash_access.trash_query`` has it set, so the
two-key row comparison ``(deleted_at, id) < (x, y)`` is exact and an index condition on
``ix_media_file_trash_user`` / ``ix_media_file_trash_org`` (``app/db/list_indexes.py``).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import and_
from sqlalchemy import func
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy import update
from sqlalchemy.orm import Query
from sqlalchemy.orm import Session
from sqlalchemy.orm import selectinload
from sqlalchemy.sql.elements import ColumnElement

from app.db.keyset import Keyset
from app.db.keyset import split_page
from app.models.media import MediaFile
from app.models.organization import OrganizationMembership
from app.services.holds.hold_guard_queries import held_pred
from app.services.holds.hold_guard_queries import not_held_pred
from app.utils.db_helpers import org_stamp_is

TRASH_KEYSET = Keyset([MediaFile.deleted_at, MediaFile.id], ["desc", "desc"])


def trash_page(
    query: Query[MediaFile], *, cursor: str | None, limit: int
) -> tuple[list[MediaFile], str | None]:
    """One page of a trash query (``trash_access.trash_query``) and the cursor after it.

    Raises:
        InvalidCursorError: ``cursor`` is not a trash cursor (the API answers 422).
    """
    values = TRASH_KEYSET.parse(cursor)
    if values is not None:
        query = query.filter(TRASH_KEYSET.predicate(values))
    rows = query.order_by(*TRASH_KEYSET.order_by()).limit(limit + 1).all()
    return split_page(rows, limit, TRASH_KEYSET)


def file_by_uuid(db: Session, file_uuid: Any) -> MediaFile | None:
    """The file with this uuid, trashed or not, or ``None``."""
    return db.scalars(select(MediaFile).where(MediaFile.uuid == file_uuid)).first()


def trash_files_query(
    db: Session, *, org_id: int | None, owner_id: int | None, hide_quarantined: bool
) -> Query[MediaFile]:
    """The trashed files of the active tenant, optionally only ``owner_id``'s and unquarantined."""
    query = db.query(MediaFile).filter(
        MediaFile.deleted_at.is_not(None), org_stamp_is(MediaFile.organization_id, org_id)
    )
    if owner_id is not None:
        query = query.filter(MediaFile.user_id == owner_id)
    if hide_quarantined:
        query = query.filter(MediaFile.is_quarantined.is_(False))
    return query


def due_predicate() -> ColumnElement[bool]:
    """Trashed, due, held by nobody, not quarantined (takedown evidence is kept)."""
    return and_(
        MediaFile.deleted_at.is_not(None),
        # The wall clock, never the transaction's now(): see trash_service's docstring.
        MediaFile.purge_after <= func.clock_timestamp(),
        not_held_pred(),
        MediaFile.is_quarantined.is_(False),
    )


def due_files(db: Session, limit: int, file_ids: Sequence[int] | None) -> list[tuple[int, str]]:
    """``(id, uuid)`` of due files, oldest due first, at most ``limit`` (optionally among ids)."""
    stmt = select(MediaFile.id, MediaFile.uuid).where(due_predicate())
    if file_ids is not None:
        stmt = stmt.where(MediaFile.id.in_([int(i) for i in file_ids]))
    rows = db.execute(stmt.order_by(MediaFile.purge_after, MediaFile.id).limit(limit)).all()
    return [(int(r[0]), str(r[1])) for r in rows]


def lock_due_file(db: Session, file_id: int) -> MediaFile | None:
    """The file, locked ``FOR UPDATE`` with its speakers, only while it is still due."""
    return db.scalars(
        select(MediaFile)
        .options(selectinload(MediaFile.speakers))
        .where(MediaFile.id == file_id, due_predicate())
        .with_for_update(of=MediaFile)
    ).first()


def lock_files(db: Session, file_ids: Sequence[int]) -> list[MediaFile]:
    """The files, lowest id first, locked ``FOR UPDATE``."""
    return list(
        db.scalars(
            select(MediaFile)
            .where(MediaFile.id.in_(list(file_ids)))
            .order_by(MediaFile.id)
            .with_for_update()
        )
    )


def clock_now(db: Session) -> Any:
    """The database's wall clock, so a stamp and every later SQL comparison share one clock."""
    return db.execute(select(func.clock_timestamp())).scalar_one()


def restore_rows(db: Session, file_ids: Sequence[int]) -> set[int]:
    """Bring the trashed rows back; the ids restored.

    Restorable = trashed and either not yet due, or held / quarantined (which the purge never
    takes). One conditional ``UPDATE``: see ``trash_service`` for why that closes the race.
    """
    return set(
        db.execute(
            update(MediaFile)
            .where(
                MediaFile.id.in_(sorted(file_ids)),
                MediaFile.deleted_at.is_not(None),
                or_(
                    MediaFile.purge_after > func.clock_timestamp(),
                    held_pred(),
                    MediaFile.is_quarantined.is_(True),
                ),
            )
            .values(deleted_at=None, deleted_by_user_id=None, purge_after=None, trash_origin=None)
            .returning(MediaFile.id)
            .execution_options(synchronize_session=False)
        ).scalars()
    )


def mark_rows_due(db: Session, file_ids: Sequence[int]) -> set[int]:
    """Make trashed, unheld, unquarantined rows due now; the ids marked."""
    return set(
        db.execute(
            update(MediaFile)
            .where(
                MediaFile.id.in_(sorted(file_ids)),
                MediaFile.deleted_at.is_not(None),
                not_held_pred(),
                MediaFile.is_quarantined.is_(False),
            )
            .values(purge_after=func.least(MediaFile.purge_after, func.clock_timestamp()))
            .returning(MediaFile.id)
            .execution_options(synchronize_session=False)
        ).scalars()
    )


def org_admin_ids(db: Session, org_ids: set[int]) -> dict[int, set[int]]:
    """The ``org:admin`` user ids of each organization."""
    admins: dict[int, set[int]] = {}
    for org_id, user_id in db.execute(
        select(OrganizationMembership.organization_id, OrganizationMembership.user_id).where(
            OrganizationMembership.organization_id.in_(org_ids),
            OrganizationMembership.role == "org:admin",
        )
    ):
        admins.setdefault(int(org_id), set()).add(int(user_id))
    return admins
