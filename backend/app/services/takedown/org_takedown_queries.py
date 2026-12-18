"""Queries behind the organization administrator's takedown screens."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm import aliased

from app.db.keyset import after
from app.db.keyset import split_page
from app.models.media import MediaFile
from app.models.organization import OrganizationMembership
from app.models.user import User
from app.services.files.admin_file_queries import TAKEDOWN_REVIEW_KEYSET
from app.services.files.admin_file_queries import takedown_review_keys
from app.services.files.admin_file_queries import takedown_review_pred


def find_org_file(db: Session, file_uuid: UUID, org_id: int) -> MediaFile | None:
    """The file with this uuid that belongs to organization ``org_id``, or ``None``."""
    return (
        db.query(MediaFile)
        .filter(MediaFile.uuid == file_uuid, MediaFile.organization_id == org_id)
        .first()
    )


def list_taken_down_files(
    db: Session, org_id: int, *, include_legal_holds: bool, cursor: str | None, limit: int
) -> tuple[list[tuple], str | None]:
    """A keyset page of the organization's taken-down files, newest first, and the next cursor.

    Each row is ``(file, owner, actor, owner_membership_id, actor_membership_id)``; the two
    membership ids are ``None`` once that person is no longer a member of the organization.
    The order is the platform queue's (:data:`TAKEDOWN_REVIEW_KEYSET`), served by
    ``ix_media_file_org_takedown_review``.

    Raises:
        InvalidCursorError: ``cursor`` is not a review-queue cursor (the API answers 422).
    """
    owner = aliased(User)
    actor = aliased(User)
    owner_member = aliased(OrganizationMembership)
    actor_member = aliased(OrganizationMembership)
    stmt = (
        select(MediaFile, owner, actor, owner_member.id, actor_member.id)
        .where(
            MediaFile.organization_id == org_id,
            takedown_review_pred(include_legal_holds=include_legal_holds),
        )
        .outerjoin(owner, owner.id == MediaFile.user_id)
        .outerjoin(actor, actor.id == MediaFile.quarantined_by)
        .outerjoin(
            owner_member,
            (owner_member.user_id == MediaFile.user_id) & (owner_member.organization_id == org_id),
        )
        .outerjoin(
            actor_member,
            (actor_member.user_id == MediaFile.quarantined_by)
            & (actor_member.organization_id == org_id),
        )
    )
    stmt = after(stmt, TAKEDOWN_REVIEW_KEYSET, TAKEDOWN_REVIEW_KEYSET.parse(cursor))
    rows = db.execute(stmt.order_by(*TAKEDOWN_REVIEW_KEYSET.order_by()).limit(limit + 1)).all()
    page, next_cursor = split_page(rows, limit, TAKEDOWN_REVIEW_KEYSET, values=takedown_review_keys)
    return [tuple(r) for r in page], next_cursor
