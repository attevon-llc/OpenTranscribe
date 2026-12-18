"""The statements of the auto-label tasks: the repository layer. Nothing here commits."""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from sqlalchemy import Row
from sqlalchemy import Select
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.models.topic import TopicSuggestion
from app.utils.db_helpers import org_stamp_is


def pending_suggestion_ids(
    db: Session,
    user_id: int,
    *,
    unheld_file_ids: Select[tuple[int]],
    file_uuids: Collection[str] | None,
    tenant_scoped: bool,
    organization_id: int | None,
) -> list[int]:
    """Ids of ``user_id``'s suggestions not yet auto-applied, in one statement.

    ``unheld_file_ids`` is the caller's legal-hold selection; ``tenant_scoped`` keeps only the
    suggestions on files of tenant ``organization_id`` (``None`` = org-less files); ``file_uuids``
    narrows to those files.
    """
    stmt = select(TopicSuggestion.id).where(
        TopicSuggestion.user_id == user_id,
        TopicSuggestion.auto_apply_completed_at.is_(None),
        TopicSuggestion.media_file_id.in_(unheld_file_ids),
    )
    if tenant_scoped:
        stmt = stmt.join(MediaFile, MediaFile.id == TopicSuggestion.media_file_id).where(
            org_stamp_is(MediaFile.organization_id, organization_id)
        )
    if file_uuids:
        stmt = stmt.where(
            TopicSuggestion.media_file_id.in_(
                select(MediaFile.id).where(MediaFile.uuid.in_(list(file_uuids)))
            )
        )
    return [int(row[0]) for row in db.execute(stmt).all()]


def file_refs_for_suggestions(db: Session, suggestion_ids: Collection[int]) -> list[Row[Any]]:
    """``(id, uuid, user_id)`` of the files the suggestions belong to, one row per file."""
    return list(
        db.execute(
            select(MediaFile.id, MediaFile.uuid, MediaFile.user_id)
            .join(TopicSuggestion, TopicSuggestion.media_file_id == MediaFile.id)
            .where(TopicSuggestion.id.in_(list(suggestion_ids)))
            .distinct()
        ).all()
    )


def suggestions_by_id(db: Session, suggestion_ids: Collection[int]) -> dict[int, TopicSuggestion]:
    """The suggestion rows named by ``suggestion_ids`` in one statement."""
    if not suggestion_ids:
        return {}
    rows = db.execute(
        select(TopicSuggestion).where(TopicSuggestion.id.in_(list(suggestion_ids)))
    ).scalars()
    return {int(row.id): row for row in rows}
