"""The statements behind the tag names watch sources store (``tag_stored_names``)."""

from __future__ import annotations

from collections.abc import Collection

from sqlalchemy import ColumnElement
from sqlalchemy import and_
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.tag import Tag
from app.models.watch_source import WatchSource


def sources_of(db: Session, tenant: tuple[str | int, ...]) -> list[WatchSource]:
    """The watch sources that store tag names, for one tenant (``("system",)``: every tenant).

    ``tenant`` is ``("org", id)``, ``("user", id)`` or ``("system",)``.
    """
    query = select(WatchSource).where(WatchSource.tag_names.is_not(None)).order_by(WatchSource.id)
    kind = tenant[0]
    if kind == "org":
        query = query.where(WatchSource.organization_id == int(tenant[1]))
    elif kind == "user":
        query = query.where(
            WatchSource.user_id == int(tenant[1]), WatchSource.organization_id.is_(None)
        )
    return list(db.scalars(query))


def tenant_tags_named(
    db: Session, org_ids: Collection[int], user_ids: Collection[int], doomed: Collection[str]
) -> list[Tag]:
    """Tags of these organizations and personal owners that may fold to a ``doomed`` name.

    A tag with a missing or empty folded name is included: the caller derives its form.
    """
    unfinished = or_(
        Tag.normalized_name.in_(list(doomed)),
        Tag.normalized_name.is_(None),
        Tag.normalized_name == "",
    )
    arms: list[ColumnElement[bool]] = []
    if org_ids:
        arms.append(Tag.organization_id.in_(list(org_ids)))
    if user_ids:
        arms.append(and_(Tag.organization_id.is_(None), Tag.user_id.in_(list(user_ids))))
    if not arms:
        return []
    return list(db.scalars(select(Tag).where(or_(*arms), unfinished)))
