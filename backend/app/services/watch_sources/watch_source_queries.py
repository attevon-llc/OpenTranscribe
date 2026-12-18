"""Queries behind the watch-source routes: sources, and the per-file import history."""

from __future__ import annotations

from sqlalchemy import func
from sqlalchemy import text
from sqlalchemy.orm import Session
from sqlalchemy.orm import selectinload

from app.db.keyset import Keyset
from app.db.keyset import split_page
from app.models.organization import OrganizationMembership
from app.models.watch_source import WatchSource
from app.models.watch_source import WatchSourceFile
from app.services.files.file_hash import import_tenant_predicate
from app.utils.sql_like import escape_like


def find_source(db: Session, source_uuid: str) -> WatchSource | None:
    """The watch source with this uuid, whoever owns it (callers apply the access rules)."""
    return db.query(WatchSource).filter(WatchSource.uuid == source_uuid).first()


def list_sources(
    db: Session, *, user_id: int, organization_id: int | None, all_owners: bool
) -> list[WatchSource]:
    """Sources in the ACTIVE tenant (NULL-safe: personal = org-less), newest first.

    ``all_owners`` widens the owner half only; the tenant filter always applies.
    """
    query = db.query(WatchSource)
    org_filter = (
        WatchSource.organization_id.is_(None)
        if organization_id is None
        else WatchSource.organization_id == organization_id
    )
    if all_owners:
        query = query.filter(org_filter)
    else:
        query = query.filter(WatchSource.user_id == user_id, org_filter)
    return query.order_by(WatchSource.created_at.desc()).all()


#: Newest tracking row first, ``id`` as the tie-break (a scan inserts many rows in one
#: transaction, all with the same ``created_at``). ``created_at`` only has a default, so its
#: NULLs sort first, PostgreSQL's default for DESC, served by a backward scan of
#: ``ix_watch_source_file_source_created``.
FILE_HISTORY_KEYSET = Keyset(
    [WatchSourceFile.created_at, WatchSourceFile.id], ["desc", "desc"], ["first", None]
)


def list_file_history(
    db: Session,
    source_id: int,
    *,
    status: str | None,
    name_contains: str | None,
    cursor: str | None,
    limit: int,
) -> tuple[list[WatchSourceFile], str | None]:
    """A keyset page of the source's tracking rows, newest first, and the cursor after it.

    ``name_contains`` is a case-insensitive substring match with the wildcards escaped, so
    a filename containing ``%`` or ``_`` is searched for literally. The linked media file is
    loaded eagerly because the caller reads it on every row (``limit`` goes up to 200). A scan
    that tracks new files while someone pages never shifts the page after the cursor.

    Raises:
        InvalidCursorError: ``cursor`` is not a file-history cursor (the API answers 422).
    """
    query = (
        db.query(WatchSourceFile)
        .options(selectinload(WatchSourceFile.media_file))
        .filter(WatchSourceFile.watch_source_id == source_id)
    )
    if status:
        query = query.filter(WatchSourceFile.status == status)
    if name_contains and name_contains.strip():
        needle = escape_like(name_contains.strip())
        query = query.filter(WatchSourceFile.filename.ilike(f"%{needle}%", escape="\\"))
    values = FILE_HISTORY_KEYSET.parse(cursor)
    if values is not None:
        query = query.filter(FILE_HISTORY_KEYSET.predicate(values))
    rows = query.order_by(*FILE_HISTORY_KEYSET.order_by()).limit(limit + 1).all()
    return split_page(rows, limit, FILE_HISTORY_KEYSET)


def file_status_counts(db: Session, source_id: int) -> dict[str, int]:
    """Tracking rows of the source grouped by stored status."""
    rows = (
        db.query(WatchSourceFile.status, func.count(WatchSourceFile.id))
        .filter(WatchSourceFile.watch_source_id == source_id)
        .group_by(WatchSourceFile.status)
        .all()
    )
    return {row[0]: row[1] for row in rows}


def find_tracked_file(db: Session, source_id: int, file_uuid: str) -> WatchSourceFile | None:
    """The tracking row with this uuid within this source, or ``None``."""
    return (
        db.query(WatchSourceFile)
        .filter(WatchSourceFile.uuid == file_uuid, WatchSourceFile.watch_source_id == source_id)
        .first()
    )


def tracked_files_by_uuid(
    db: Session, source_id: int, file_uuids: list[str]
) -> list[WatchSourceFile]:
    """The source's tracking rows among ``file_uuids``."""
    return (
        db.query(WatchSourceFile)
        .filter(
            WatchSourceFile.watch_source_id == source_id,
            WatchSourceFile.uuid.in_(file_uuids),
        )
        .all()
    )


def find_source_by_id(db: Session, source_id: int) -> WatchSource | None:
    """The source with this primary key, or ``None``."""
    return db.query(WatchSource).filter(WatchSource.id == source_id).first()


def find_tracked_file_by_id(db: Session, row_id: int) -> WatchSourceFile | None:
    """The tracking row with this primary key, or ``None``."""
    return db.query(WatchSourceFile).filter(WatchSourceFile.id == row_id).first()


def find_tracked_file_by_path(
    db: Session, source_id: int, remote_path: str
) -> WatchSourceFile | None:
    """The source's tracking row for ``remote_path``, or ``None``."""
    return (
        db.query(WatchSourceFile)
        .filter(
            WatchSourceFile.watch_source_id == source_id,
            WatchSourceFile.remote_path == remote_path,
        )
        .first()
    )


def owner_is_org_member(db: Session, organization_id: int, user_id: int) -> bool:
    """Whether the user is a member of the organization."""
    return (
        db.query(OrganizationMembership.id)
        .filter(
            OrganizationMembership.organization_id == organization_id,
            OrganizationMembership.user_id == user_id,
        )
        .first()
        is not None
    )


def find_imported_duplicate(
    db: Session, imohash: str, row_id: int, org_id: int | None, owner_id: int
) -> WatchSourceFile | None:
    """The oldest imported tracking row, of ANY source in the owner's tenant, with this hash.

    ``row_id`` is excluded so the row being processed never matches itself; oldest first so the
    match is deterministic and names the original import.
    """
    return (
        db.query(WatchSourceFile)
        .join(WatchSource, WatchSource.id == WatchSourceFile.watch_source_id)
        .filter(
            WatchSourceFile.imohash == imohash,
            WatchSourceFile.id != row_id,
            WatchSourceFile.status == "imported",
            import_tenant_predicate(
                db, WatchSource.organization_id, WatchSource.user_id, org_id, owner_id
            ),
        )
        .order_by(WatchSourceFile.id)
        .first()
    )


def list_local_fs_event_sources(db: Session) -> list[WatchSource]:
    """Every enabled local source that wants file-system events."""
    return (
        db.query(WatchSource)
        .filter(
            WatchSource.is_enabled.is_(True),
            WatchSource.source_type == "local",
            WatchSource.use_fs_events.is_(True),
        )
        .order_by(WatchSource.id)
        .all()
    )


def suspend_idle_transaction_timeout(db: Session) -> None:
    """Exempt THIS transaction from the server's idle-in-transaction backstop (``SET LOCAL``).

    Reverts at commit or rollback, so it cannot leak to the next use of the pooled connection.
    """
    db.execute(text("SET LOCAL idle_in_transaction_session_timeout = 0"))
