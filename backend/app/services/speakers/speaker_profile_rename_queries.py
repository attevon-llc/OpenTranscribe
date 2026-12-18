"""Reads behind renaming a profile's member speakers. Functions never commit."""

from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.tenancy import OrgScope
from app.core.tenancy import _Unscoped
from app.models.speaker import Speaker
from app.services.access.permission_queries import file_ids_in_scope
from app.services.holds.hold_guard import held_file_ids


def profile_members_on_files(
    db: Session,
    profile_id: int,
    restrict_to_user_id: int | None,
    organization_id: OrgScope,
    media_file_ids: Any,
) -> list[Speaker]:
    """The profile's member speakers whose file is in ``media_file_ids`` (a subquery), in one tenant.

    The caller passes ``unheld_file_ids()``: the hold guard stays visible in the service.

    ``restrict_to_user_id`` limits them to one owner (``None`` = every owner). A speaker's
    tenant is its FILE's, so ``organization_id`` is judged on the file (``None`` = files with no
    organization, ``UNSCOPED`` = no tenant gate).
    """
    query = db.query(Speaker).filter(
        Speaker.profile_id == profile_id,
        Speaker.media_file_id.in_(media_file_ids),
    )
    if restrict_to_user_id is not None:
        query = query.filter(Speaker.user_id == restrict_to_user_id)
    if not isinstance(organization_id, _Unscoped):
        query = query.filter(Speaker.media_file_id.in_(file_ids_in_scope(organization_id)))
    return query.all()


def held_member_count(db: Session, profile_id: int) -> int:
    """How many of the profile's member speakers are on a held file."""
    return int(
        db.query(func.count(Speaker.id))
        .filter(
            Speaker.profile_id == profile_id,
            Speaker.media_file_id.in_(held_file_ids()),
        )
        .scalar()
        or 0
    )
