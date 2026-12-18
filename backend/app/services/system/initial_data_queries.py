"""Reads behind the first-start seed (``app.initial_data``): admin accounts, system tags, prompts.

One statement per function, the session first, nothing commits.
"""

from __future__ import annotations

from collections.abc import Collection

from sqlalchemy import exists
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.role_names import ROLE_SUPER_ADMIN
from app.models.prompt import SummaryPrompt
from app.models.tag import Tag
from app.models.user import User


def legacy_superusers(db: Session) -> list[User]:
    """Accounts whose ``is_superuser`` mirror disagrees with a ``role`` below super_admin."""
    return list(
        db.scalars(
            select(User)
            .where(User.is_superuser.is_(True), User.role != ROLE_SUPER_ADMIN)
            .order_by(User.id)
        ).all()
    )


def admin_exists(db: Session) -> bool:
    """Whether any super_admin (or legacy superuser) account exists."""
    return bool(
        db.scalar(
            select(exists().where(or_(User.role == ROLE_SUPER_ADMIN, User.is_superuser.is_(True))))
        )
    )


def system_tags_by_name(db: Session, names: Collection[str]) -> dict[str, Tag]:
    """The shared (ownerless, org-less) tags with these names, keyed by name."""
    rows = db.scalars(
        select(Tag)
        .where(Tag.name.in_(list(names)), Tag.user_id.is_(None), Tag.organization_id.is_(None))
        .order_by(Tag.id.desc())
    ).all()
    # Oldest row wins, as the old per-name ``.first()`` did.
    return {tag.name: tag for tag in rows}


def system_prompts_by_content_type(
    db: Session, content_types: Collection[str]
) -> dict[str, SummaryPrompt]:
    """The system-default prompts of these content types, keyed by content type."""
    rows = db.scalars(
        select(SummaryPrompt)
        .where(
            SummaryPrompt.is_system_default.is_(True),
            SummaryPrompt.content_type.in_(list(content_types)),
        )
        .order_by(SummaryPrompt.id.desc())
    ).all()
    return {str(prompt.content_type): prompt for prompt in rows}
