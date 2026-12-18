"""The statements behind the vocabulary changes (``tag_operations``). Nothing here commits."""

from __future__ import annotations

from collections.abc import Collection
from collections.abc import Sequence
from typing import Any
from typing import cast
from uuid import UUID

from sqlalchemy import ColumnElement
from sqlalchemy import CursorResult
from sqlalchemy import and_
from sqlalchemy import case
from sqlalchemy import delete
from sqlalchemy import distinct
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.tag import FileTag
from app.models.tag import Tag
from app.services.tags.tag_scope import TagScope
from app.services.tags.tag_scope import in_tenant
from app.services.tags.tag_scope import system_tag
from app.services.tags.tag_scope_queries import openable_file_ids

TagImpactRow = tuple[int, UUID, str, int, int]


def _counts(db: Session, scope: TagScope) -> tuple[ColumnElement[int], ColumnElement[int]]:
    openable = openable_file_ids(db, scope)
    reachable = func.count(
        distinct(case((FileTag.media_file_id.in_(openable), FileTag.media_file_id)))
    )
    return reachable, func.count(distinct(FileTag.media_file_id))


def impact_per_tag(db: Session, scope: TagScope, tag_ids: Collection[int]) -> list[TagImpactRow]:
    """Per tag: id, public id, name, files the caller can open that carry it, files overall."""
    reachable, overall = _counts(db, scope)
    linked = FileTag.media_file_id.is_not(None)
    rows = db.execute(
        select(Tag.id, Tag.uuid, Tag.name, reachable, overall)
        .select_from(Tag)
        .outerjoin(FileTag, and_(FileTag.tag_id == Tag.id, linked))
        .where(Tag.id.in_(list(tag_ids)))
        .group_by(Tag.id)
    )
    return [(row[0], row[1], row[2], int(row[3]), int(row[4])) for row in rows]


def impact_totals(db: Session, scope: TagScope, tag_ids: Collection[int]) -> tuple[int, int]:
    """Files the caller can open, and files overall, carrying any of the tags (each once)."""
    reachable, overall = _counts(db, scope)
    linked = FileTag.media_file_id.is_not(None)
    mine, everyone = db.execute(
        select(reachable, overall).where(FileTag.tag_id.in_(list(tag_ids)), linked)
    ).one()
    return int(mine), int(everyone)


def delete_associations(db: Session, tag_ids: Sequence[int]) -> None:
    """Remove every association of the tags."""
    db.execute(delete(FileTag).where(FileTag.tag_id.in_(list(tag_ids))))


def sweep_unused_tags(db: Session, scope: TagScope, *, all_users: bool) -> int:
    """Delete tags no file carries anywhere (system tags stay); return how many went.

    ``all_users`` sweeps every account's tags, otherwise the caller's own in the request tenant.
    """
    carried = select(FileTag.id).where(FileTag.tag_id == Tag.id).exists()
    sweep = delete(Tag).where(~carried, ~system_tag())
    if not all_users:
        sweep = sweep.where(
            Tag.user_id == scope.user_id, in_tenant(scope.user_id, scope.organization_id)
        )
    outcome = cast(
        "CursorResult[Any]",
        db.execute(sweep, execution_options={"synchronize_session": "fetch"}),
    )
    return int(outcome.rowcount or 0)


def first_system_tag(db: Session, form: str, *, besides: int) -> Tag | None:
    """The lowest-id system tag with folded name ``form``, other than ``besides``."""
    query = select(Tag).where(system_tag(), Tag.normalized_name == form, Tag.id != besides)
    return db.scalars(query.order_by(Tag.id).limit(1)).first()


def tags_with_forms(db: Session, forms: Collection[str]) -> list[Tag]:
    """Every tag, of any tenant, whose folded name is one of ``forms``, in id order."""
    return list(
        db.scalars(select(Tag).where(Tag.normalized_name.in_(list(forms))).order_by(Tag.id))
    )
