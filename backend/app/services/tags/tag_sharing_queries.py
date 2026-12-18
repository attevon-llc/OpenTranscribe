"""The statements behind sharing a tag with users and groups (``tag_sharing``).

Nothing here commits.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.orm import Session

from app.models.group import UserGroup
from app.models.group import UserGroupMember
from app.models.sharing import TagShare
from app.models.tag import Tag
from app.models.user import User


def get_tag(db: Session, tag_id: int) -> Tag:
    """The tag row for an id the caller already proved writable (raises if it is gone)."""
    return db.query(Tag).filter(Tag.id == tag_id).one()


def get_share(db: Session, tag_id: int, share_uuid: UUID) -> TagShare | None:
    """One grant on a tag by its public id, or None."""
    return db.query(TagShare).filter(TagShare.tag_id == tag_id, TagShare.uuid == share_uuid).first()


def list_shares(db: Session, tag_id: int) -> list[TagShare]:
    """Every grant on a tag, newest first."""
    return (
        db.query(TagShare)
        .filter(TagShare.tag_id == tag_id)
        .order_by(TagShare.created_at.desc(), TagShare.id.desc())
        .all()
    )


def find_share(
    db: Session, tag_id: int, target_user_id: int | None, target_group_id: int | None
) -> TagShare | None:
    """The grant of the tag to exactly this user or group, or None."""
    return (
        db.query(TagShare)
        .filter(
            TagShare.tag_id == tag_id,
            TagShare.target_user_id == target_user_id,
            TagShare.target_group_id == target_group_id,
        )
        .first()
    )


def user_exists(db: Session, user_id: int) -> bool:
    """Whether an account has this id."""
    return db.query(User).filter(User.id == user_id).first() is not None


def group_exists(db: Session, group_id: int) -> bool:
    """Whether a group has this id."""
    return db.query(UserGroup).filter(UserGroup.id == group_id).first() is not None


def is_group_member(db: Session, group_id: int, user_id: int) -> bool:
    """Whether the user belongs to the group."""
    member = (
        db.query(UserGroupMember.id)
        .filter(UserGroupMember.group_id == group_id, UserGroupMember.user_id == user_id)
        .first()
    )
    return member is not None
