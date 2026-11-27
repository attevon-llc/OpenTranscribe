"""Which tags a request may see, resolve onto or write: the tag plane's tenant boundary.

A tag is **system** (no tenant, published to everyone), **organization** (stamped with an
organization; every member shares it) or **personal** (no organization, one owner). Everything
that decides which of those rows a request reaches lives here, so no query re-derives it.

Predicates return SQL expressions for ``Query.filter`` / ``select().where``; the ``tag_*``
and ``is_*`` helpers are their Python twins for rows already loaded.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from sqlalchemy import ColumnElement
from sqlalchemy import Select
from sqlalchemy import Subquery
from sqlalchemy import and_
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.orm import Session

from app.core.tenancy import UNSCOPED
from app.core.tenancy import OrgScope
from app.models.group import UserGroupMember
from app.models.media import MediaFile
from app.models.sharing import TagShare
from app.models.tag import FileTag
from app.models.tag import Tag
from app.services.file_availability import available_pred
from app.services.permission_service import PermissionService

TagOwnership = Literal["mine", "system", "shared_with_me"]

OWNERSHIP_MINE: TagOwnership = "mine"
OWNERSHIP_SYSTEM: TagOwnership = "system"
OWNERSHIP_SHARED_WITH_ME: TagOwnership = "shared_with_me"
TAG_OWNERSHIPS: tuple[TagOwnership, ...] = (
    OWNERSHIP_MINE,
    OWNERSHIP_SYSTEM,
    OWNERSHIP_SHARED_WITH_ME,
)


# --- system tags ---------------------------------------------------------------------------


def is_system_tag(tag: Tag) -> bool:
    """True when the row has neither an owner nor an organization.

    A missing owner alone is not enough: an organization tag keeps its row after its creator's
    account is gone.
    """
    return tag.user_id is None and tag.organization_id is None


def system_tag() -> ColumnElement[bool]:
    """SQL form of :func:`is_system_tag`."""
    return and_(Tag.user_id.is_(None), Tag.organization_id.is_(None))


# --- tenants -------------------------------------------------------------------------------


def in_tenant(user_id: int, organization_id: int | None) -> ColumnElement[bool]:
    """Rows of the request tenant: the organization's, or the caller's own personal ones.

    Never includes system rows.
    """
    if organization_id is not None:
        return Tag.organization_id == organization_id
    return and_(Tag.user_id == user_id, Tag.organization_id.is_(None))


def tag_in_tenant(tag: Tag, user_id: int, organization_id: int | None) -> bool:
    """Python form of :func:`in_tenant`."""
    if organization_id is not None:
        return tag.organization_id == organization_id
    return tag.user_id == user_id and tag.organization_id is None


def owned_or_system(user_id: int, organization_id: int | None) -> ColumnElement[bool]:
    """The tags a name may resolve onto: the request tenant's own, or the system's."""
    return or_(in_tenant(user_id, organization_id), system_tag())


def tenant_bound_or_system(organization_id: int | None) -> ColumnElement[bool]:
    """Tags of a tenant whoever created them, or system tags.

    Used where the question is "may this tag sit on a file of that tenant", which does not
    depend on the caller.
    """
    return or_(_in_tenant_of_anyone(organization_id), system_tag())


def _in_tenant_of_anyone(organization_id: int | None) -> ColumnElement[bool]:
    if organization_id is not None:
        return Tag.organization_id == organization_id
    return Tag.organization_id.is_(None)


def tenant_key(tag: Tag) -> tuple[str] | tuple[str, int]:
    """A hashable identity for the tenant a tag belongs to."""
    if tag.organization_id is not None:
        return ("org", int(tag.organization_id))
    if tag.user_id is None:
        return ("system",)
    return ("user", int(tag.user_id))


def tenant_first() -> tuple[InstrumentedAttribute[int | None], InstrumentedAttribute[int | None]]:
    """``order_by`` columns that sort a tenant row ahead of a same-named system row.

    Ascending order puts NULLs last on Postgres, and a system row has both columns NULL.
    """
    return (Tag.organization_id, Tag.user_id)


# --- writing -------------------------------------------------------------------------------


@dataclass(frozen=True)
class TagWriteRights:
    """What the caller may change, as the write routes enforce it.

    Attributes:
        user_id: The caller.
        organization_id: The request tenant (None = personal workspace).
        can_write_system: May rewrite the shared vocabulary.
        is_org_admin: May rewrite any tag of the request organization.
        refused: A support grant is in force; nothing is writable.
    """

    user_id: int
    organization_id: int | None
    can_write_system: bool
    is_org_admin: bool = False
    refused: bool = False

    def permits(self, tag: Tag) -> bool:
        """Whether the caller may rename, merge, delete or share ``tag``."""
        if self.refused:
            return False
        if is_system_tag(tag):
            return self.can_write_system
        if not tag_in_tenant(tag, self.user_id, self.organization_id):
            return False
        if tag.user_id == self.user_id:
            return True
        return tag.organization_id is not None and self.is_org_admin


# --- reading -------------------------------------------------------------------------------


def tag_ownership(tag: Tag, user_id: int) -> TagOwnership:
    """The tag's relation to ``user_id``, as the wire reports it."""
    if is_system_tag(tag):
        return OWNERSHIP_SYSTEM
    if tag.user_id == user_id:
        return OWNERSHIP_MINE
    return OWNERSHIP_SHARED_WITH_ME


def shared_with(user_id: int) -> Select[tuple[int]]:
    """Ids of the tags granted to the caller, directly or through a group they belong to."""
    caller_groups = select(UserGroupMember.group_id).where(UserGroupMember.user_id == user_id)
    return select(TagShare.tag_id).where(
        or_(TagShare.target_user_id == user_id, TagShare.target_group_id.in_(caller_groups))
    )


def accessible_file_ids_subquery(
    db: Session, user_id: int, organization_id: OrgScope = UNSCOPED
) -> Subquery:
    """Ids of the files the caller may open (ownership, shares and the tenant gate).

    Availability (trash, quarantine) is not part of it; callers add it where it matters.
    The method is looked up at call time so a failure in it reaches the caller.
    """
    return PermissionService.get_accessible_file_ids_subquery(
        db, user_id, organization_id=organization_id
    )


def visible_to(db: Session, user_id: int, organization_id: int | None) -> ColumnElement[bool]:
    """Every tag the caller can see: their own, system, granted, or on a file they can open.

    The last two arms stay inside the request tenant, and a file only counts while it is
    neither trashed nor quarantined.
    """
    accessible = accessible_file_ids_subquery(db, user_id, organization_id)
    on_open_file = (
        select(FileTag.tag_id)
        .join(MediaFile, MediaFile.id == FileTag.media_file_id)
        .where(FileTag.media_file_id.in_(select(accessible)), available_pred())
    )
    reached = or_(Tag.id.in_(shared_with(user_id)), Tag.id.in_(on_open_file))
    return or_(
        owned_or_system(user_id, organization_id),
        and_(_in_tenant_of_anyone(organization_id), reached),
    )


def visible_tag_id(
    db: Session, tag_uuid: UUID, user_id: int, organization_id: int | None
) -> int | None:
    """Internal id of the tag with this public id when the caller can see it, else None."""
    return db.scalar(
        select(Tag.id).where(Tag.uuid == tag_uuid, visible_to(db, user_id, organization_id))
    )
