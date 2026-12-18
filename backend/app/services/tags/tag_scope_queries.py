"""The statements behind the tag plane's visibility rules (:mod:`app.services.tags.tag_scope`).

``tag_scope`` holds the predicates that decide which tag rows a request reaches; the functions
here build and run the statements that need a session: the files a caller may open, the tags
granted to them, and the tags they can see. Nothing here commits.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import ColumnElement
from sqlalchemy import CompoundSelect
from sqlalchemy import Select
from sqlalchemy import and_
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy import union
from sqlalchemy.orm import Session

from app.models.group import UserGroupMember
from app.models.media import MediaFile
from app.models.sharing import TagShare
from app.models.tag import FileTag
from app.models.tag import Tag
from app.services.access.permission_service import PermissionService
from app.services.files.file_availability import available_pred
from app.services.tags.tag_scope import TagScope
from app.services.tags.tag_scope import in_tenant_of_anyone
from app.services.tags.tag_scope import owned_or_system


def openable_file_ids(db: Session, scope: TagScope) -> Select[tuple[int]]:
    """``SELECT`` of the files ``scope``'s user may open in its tenant (owned, shared, gated).

    Trash and quarantine are not applied; callers add them where they matter. The
    permission method is resolved on every call, so a failure inside it reaches the caller.
    """
    granted = PermissionService.get_accessible_file_ids_subquery(
        db, scope.user_id, organization_id=scope.organization_id
    )
    return select(granted)


def shared_with(user_id: int) -> CompoundSelect[tuple[int]]:
    """Ids of the tags granted to the caller, directly or through a group they belong to."""
    caller_groups = select(UserGroupMember.group_id).where(UserGroupMember.user_id == user_id)
    direct = select(TagShare.tag_id).where(TagShare.target_user_id == user_id)
    through_group = select(TagShare.tag_id).where(TagShare.target_group_id.in_(caller_groups))
    # Two index probes, not one scan of ``tag_share`` under an OR that no index can serve.
    return union(direct, through_group)


def visible_to(db: Session, user_id: int, organization_id: int | None) -> ColumnElement[bool]:
    """Every tag the caller can see: their own, system, granted, or on a file they can open.

    The last two arms stay inside the request tenant, and a file only counts while it is
    neither trashed nor quarantined.
    """
    openable = openable_file_ids(db, TagScope(user_id, organization_id))
    on_open_file = (
        select(FileTag.tag_id)
        .join(MediaFile, MediaFile.id == FileTag.media_file_id)
        .where(FileTag.media_file_id.in_(openable), available_pred())
    )
    reached = or_(Tag.id.in_(shared_with(user_id)), Tag.id.in_(on_open_file))
    return or_(
        owned_or_system(user_id, organization_id),
        and_(in_tenant_of_anyone(organization_id), reached),
    )


def visible_tag_id(
    db: Session, tag_uuid: UUID, user_id: int, organization_id: int | None
) -> int | None:
    """Internal id of the tag with this public id when the caller can see it, else None."""
    return db.scalar(
        select(Tag.id).where(Tag.uuid == tag_uuid, visible_to(db, user_id, organization_id))
    )
