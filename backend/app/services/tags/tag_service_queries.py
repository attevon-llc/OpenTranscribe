"""The statements behind tag name resolution and change announcements (``tag_service``).

Every lookup is bounded to the tags a scope reaches (its tenant's own and the system's), a
tenant row ahead of a same-named system row. Nothing here commits.
"""

from __future__ import annotations

from collections.abc import Collection
from collections.abc import Iterable
from uuid import UUID

from sqlalchemy import Select
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.models.tag import FileTag
from app.models.tag import Tag
from app.services.tags.tag_scope import TagScope
from app.services.tags.tag_scope import owned_or_system
from app.services.tags.tag_scope import tenant_bound_or_system
from app.services.tags.tag_scope import tenant_first


def _reachable(scope: TagScope) -> Select[tuple[Tag]]:
    reach = owned_or_system(scope.user_id, scope.organization_id)
    return select(Tag).where(reach).order_by(*tenant_first(), Tag.id)


def tags_by_uuid(db: Session, tag_uuids: Iterable[UUID]) -> dict[UUID, Tag]:
    """The tags with these public ids, in one query; unknown ids are absent."""
    wanted = list(dict.fromkeys(tag_uuids))
    if not wanted:
        return {}
    return {tag.uuid: tag for tag in db.scalars(select(Tag).where(Tag.uuid.in_(wanted)))}


def tags_in_reach(db: Session, scope: TagScope) -> list[Tag]:
    """Every tag a name can resolve onto in ``scope``, tenant rows ahead of system rows."""
    return list(db.scalars(_reachable(scope)))


def tags_in_reach_by_id(db: Session, scope: TagScope) -> list[Tag]:
    """Every tag in ``scope``'s reach in id order."""
    reach = owned_or_system(scope.user_id, scope.organization_id)
    return list(db.scalars(select(Tag).where(reach).order_by(Tag.id)))


def first_by_form(db: Session, scope: TagScope, form: str) -> Tag | None:
    """The first tag in reach whose folded name is ``form``."""
    return db.scalars(_reachable(scope).where(Tag.normalized_name == form)).first()


def first_by_name(db: Session, scope: TagScope, name: str) -> Tag | None:
    """The first tag in reach whose stored name is exactly ``name``."""
    return db.scalars(_reachable(scope).where(Tag.name == name)).first()


def by_forms(db: Session, scope: TagScope, forms: Collection[str]) -> list[Tag]:
    """The tags in reach whose folded name is one of ``forms``, preferred first."""
    return list(db.scalars(_reachable(scope).where(Tag.normalized_name.in_(list(forms)))))


def by_names(db: Session, scope: TagScope, names: Collection[str]) -> list[Tag]:
    """The tags in reach whose stored name is one of ``names``, preferred first."""
    return list(db.scalars(_reachable(scope).where(Tag.name.in_(list(names)))))


def carried_by(db: Session, organization_id: int | None, file_id: int, form: str) -> Tag | None:
    """A tag on the file with folded name ``form``, allowed on a file of that tenant.

    Whoever created it counts; a tenant row comes ahead of a same-named system row.
    """
    query = (
        select(Tag)
        .join(FileTag, FileTag.tag_id == Tag.id)
        .where(
            FileTag.media_file_id == file_id,
            Tag.normalized_name == form,
            tenant_bound_or_system(organization_id),
        )
        .order_by(*tenant_first(), Tag.id)
    )
    return db.scalars(query).first()


def file_owner_ids(db: Session, file_ids: list[int]) -> list[int]:
    """The distinct owners of these files (files without an owner are skipped)."""
    owners = select(MediaFile.user_id).where(
        MediaFile.id.in_(file_ids), MediaFile.user_id.is_not(None)
    )
    return list(db.scalars(owners.distinct()))
