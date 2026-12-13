"""Read-side queries behind the erasure ledger and receipt endpoints."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.keyset import Keyset
from app.db.keyset import after
from app.db.keyset import split_page
from app.models.erasure import ErasureLedgerEntry
from app.models.erasure import ErasureReceipt
from app.models.media import MediaFile

#: Subject types an organization admin may read receipts for.
ORG_VISIBLE_SUBJECT_TYPES = ("org_member", "file")


#: Newest request first, ``id`` as the tie-break.
LEDGER_KEYSET = Keyset([ErasureLedgerEntry.requested_at, ErasureLedgerEntry.id], ["desc", "desc"])


def list_ledger_page(
    db: Session, *, status: str | None, cursor: str | None, limit: int
) -> tuple[list[ErasureLedgerEntry], str | None, dict[int, str]]:
    """A keyset page of ledger entries (newest first), the next cursor and latest receipt outcomes.

    The third item maps each entry's id to the outcome of its latest receipt.

    Raises:
        InvalidCursorError: ``cursor`` is not a ledger cursor (the API answers 422).
    """
    query = select(ErasureLedgerEntry)
    if status:
        query = query.where(ErasureLedgerEntry.status == status)
    query = after(query, LEDGER_KEYSET, LEDGER_KEYSET.parse(cursor))
    rows = list(
        db.execute(query.order_by(*LEDGER_KEYSET.order_by()).limit(limit + 1)).scalars().all()
    )
    entries, next_cursor = split_page(rows, limit, LEDGER_KEYSET)
    latest: dict[int, str] = {}
    if entries:
        for receipt in db.execute(
            select(ErasureReceipt)
            .where(ErasureReceipt.ledger_entry_id.in_([e.id for e in entries]))
            .order_by(ErasureReceipt.generated_at, ErasureReceipt.id)
        ).scalars():
            latest[int(receipt.ledger_entry_id)] = str(receipt.outcome)
    return entries, next_cursor, latest


def get_ledger_entry(db: Session, ledger_uuid: UUID) -> ErasureLedgerEntry | None:
    """The ledger entry with this uuid, or ``None``."""
    return db.execute(
        select(ErasureLedgerEntry).where(ErasureLedgerEntry.uuid == ledger_uuid)
    ).scalar_one_or_none()


def get_org_ledger_entry(db: Session, ledger_uuid: UUID, org_id: int) -> ErasureLedgerEntry | None:
    """The member or file erasure of organization *org_id* with this uuid, or ``None``."""
    return db.execute(
        select(ErasureLedgerEntry).where(
            ErasureLedgerEntry.uuid == ledger_uuid,
            ErasureLedgerEntry.subject_type.in_(ORG_VISIBLE_SUBJECT_TYPES),
            ErasureLedgerEntry.subject_organization_id == org_id,
        )
    ).scalar_one_or_none()


def list_receipts(db: Session, entry: ErasureLedgerEntry) -> list[ErasureReceipt]:
    """Receipts of *entry*, newest first."""
    return list(
        db.execute(
            select(ErasureReceipt)
            .where(ErasureReceipt.ledger_entry_id == entry.id)
            .order_by(ErasureReceipt.generated_at.desc(), ErasureReceipt.id.desc())
        )
        .scalars()
        .all()
    )


def find_file(db: Session, file_uuid: UUID, org_id: int | None) -> MediaFile | None:
    """The recording with this uuid, restricted to organization *org_id* when given."""
    query = select(MediaFile).where(MediaFile.uuid == file_uuid)
    if org_id is not None:
        query = query.where(MediaFile.organization_id == org_id)
    return db.execute(query).scalar_one_or_none()
