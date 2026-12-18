"""Reads behind the speaker-provenance view. Functions take a ``Session`` and never commit."""

from collections.abc import Collection
from typing import Any

from sqlalchemy.orm import Session

from app.models.erasure import ErasureLedgerEntry
from app.models.media import MediaFile
from app.models.user import User


def erasure_subjects(db: Session, user_ids: Collection[int]) -> list[tuple[int, Any]]:
    """``(user id, user uuid)`` of the user-erasure ledger entries naming these accounts."""
    rows = (
        db.query(ErasureLedgerEntry.subject_user_id, ErasureLedgerEntry.subject_user_uuid)
        .filter(
            ErasureLedgerEntry.subject_type == "user",
            ErasureLedgerEntry.subject_user_id.in_(list(user_ids)),
        )
        .all()
    )
    return [(int(user_id), user_uuid) for user_id, user_uuid in rows]


def actor_names(db: Session, user_ids: Collection[int]) -> dict[int, dict[str, Any]]:
    """``{id: {"uuid", "name"}}`` of these users; the name is the full name, else the email."""
    rows = (
        db.query(User.id, User.uuid, User.full_name, User.email)
        .filter(User.id.in_(list(user_ids)))
        .all()
    )
    return {int(u.id): {"uuid": u.uuid, "name": u.full_name or u.email} for u in rows}


def file_access_rows(
    db: Session, media_file_ids: Collection[int]
) -> dict[int, tuple[Any, Any, Any]]:
    """``{file id: (owner id, organization id, uuid)}`` for these files."""
    rows = (
        db.query(MediaFile.id, MediaFile.user_id, MediaFile.organization_id, MediaFile.uuid)
        .filter(MediaFile.id.in_(list(media_file_ids)))
        .all()
    )
    return {int(r[0]): (r[1], r[2], r[3]) for r in rows}
