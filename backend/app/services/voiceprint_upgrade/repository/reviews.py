"""The review queue: insert (idempotent), list newest first, count, get, resolve.

``confidence`` is RAW cosine, never the OpenSearch ``(1 + cosine) / 2`` score.
"""

from __future__ import annotations

import heapq
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models.voiceprint_upgrade import SpeakerIdentityReview
from app.services.voiceprint_upgrade.repository._common import page as _page
from app.services.voiceprint_upgrade.repository._common import rows_changed
from app.services.voiceprint_upgrade.vocab import ReviewReason
from app.services.voiceprint_upgrade.vocab import ReviewResolution


@dataclass(frozen=True)
class NewReview:
    """One question to put to a person. ``confidence`` is RAW cosine."""

    speaker_id: int
    media_file_id: int
    owner_user_id: int
    reason: ReviewReason
    organization_id: int | None = None
    current_profile_id: int | None = None
    candidate_profile_id: int | None = None
    confidence: float | None = None
    run_id: int | None = None


def insert_reviews(db: Session, rows: Sequence[NewReview]) -> int:
    """Insert reviews, skipping a speaker that already has an open one for the same reason.

    ``ON CONFLICT (speaker_id, reason) WHERE resolved_at IS NULL DO NOTHING``, so a resumed run
    creates no duplicate. Returns how many rows were created.
    """
    if not rows:
        return 0
    values = [
        {
            "run_id": r.run_id,
            "speaker_id": r.speaker_id,
            "media_file_id": r.media_file_id,
            "owner_user_id": r.owner_user_id,
            "organization_id": r.organization_id,
            "reason": ReviewReason(r.reason).value,
            "current_profile_id": r.current_profile_id,
            "candidate_profile_id": r.candidate_profile_id,
            "confidence": r.confidence,
        }
        for r in rows
    ]
    stmt = (
        pg_insert(SpeakerIdentityReview)
        .on_conflict_do_nothing(
            index_elements=["speaker_id", "reason"], index_where=text("resolved_at IS NULL")
        )
        .returning(SpeakerIdentityReview.id)
    )
    return len(db.execute(stmt, values).all())


@dataclass(frozen=True)
class ReviewScope:
    """Whose open reviews a viewer may see: their own, and those of organizations they administer."""

    owner_user_id: int | None = None
    organization_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class ReviewCursor:
    """Keyset position in a newest-first review list."""

    created_at: datetime
    id: int


@dataclass(frozen=True)
class ReviewRow:
    """A review with the public keys of what it points at. Names are NOT here: the service reads
    them through the redacting helpers."""

    id: int
    uuid: str
    run_id: int | None
    reason: str
    confidence: float | None
    created_at: datetime
    resolved_at: datetime | None
    resolution: str | None
    speaker_id: int
    speaker_uuid: str
    media_file_id: int
    media_file_uuid: str
    owner_user_id: int
    organization_id: int | None
    current_profile_id: int | None
    current_profile_uuid: str | None
    candidate_profile_id: int | None
    candidate_profile_uuid: str | None


_REVIEW_SELECT = """
    SELECT r.id, r.uuid, r.run_id, r.reason, r.confidence, r.created_at, r.resolved_at,
           r.resolution, r.speaker_id, sp.uuid AS speaker_uuid, r.media_file_id,
           mf.uuid AS media_file_uuid, r.owner_user_id, r.organization_id,
           r.current_profile_id, cp.uuid AS current_profile_uuid,
           r.candidate_profile_id, kp.uuid AS candidate_profile_uuid
    FROM speaker_identity_review r
    JOIN speaker sp ON sp.id = r.speaker_id
    JOIN media_file mf ON mf.id = r.media_file_id
    LEFT JOIN speaker_profile cp ON cp.id = r.current_profile_id
    LEFT JOIN speaker_profile kp ON kp.id = r.candidate_profile_id
"""
_REVIEW_PAGE = """
    WHERE {scope} AND r.resolved_at IS NULL {after}
    ORDER BY r.created_at DESC, r.id DESC LIMIT :limit
"""
_REVIEW_AFTER = "AND (r.created_at, r.id) < (:after_at, :after_id)"


def _review_row(row: Mapping[Any, Any]) -> ReviewRow:
    data = dict(row)
    for key in ("uuid", "current_profile_uuid", "candidate_profile_uuid"):
        data[key] = str(data[key]) if data[key] is not None else None
    data["speaker_uuid"] = str(data["speaker_uuid"])
    data["media_file_uuid"] = str(data["media_file_uuid"])
    return ReviewRow(**data)


def _review_scan(
    db: Session, scope_sql: str, params: dict[str, Any], after: ReviewCursor | None, limit: int
) -> list[ReviewRow]:
    page = _REVIEW_PAGE.format(scope=scope_sql, after=_REVIEW_AFTER if after else "")
    bound = {**params, "limit": limit}
    if after:
        bound.update(after_at=after.created_at, after_id=after.id)
    rows = db.execute(text(_REVIEW_SELECT + page), bound).mappings().all()
    return [_review_row(r) for r in rows]


def list_reviews(
    db: Session, scope: ReviewScope, after: ReviewCursor | None = None, limit: int = 50
) -> list[ReviewRow]:
    """Open reviews of ``scope``, newest first, keyset-paged on ``(created_at, id)``.

    One index scan per source (the viewer's own queue through
    ``ix_speaker_identity_review_owner_open``, each administered organization's through
    ``ix_speaker_identity_review_org_open``); the streams are merged and de-duplicated in Python,
    at most ``limit`` rows per stream, so a page never depends on the queue's total size.
    """
    size = _page(limit)
    streams: list[list[ReviewRow]] = []
    if scope.owner_user_id is not None:
        streams.append(
            _review_scan(
                db, "r.owner_user_id = :owner", {"owner": scope.owner_user_id}, after, size
            )
        )
    for org_id in scope.organization_ids:
        streams.append(_review_scan(db, "r.organization_id = :org", {"org": org_id}, after, size))
    merged = heapq.merge(*streams, key=lambda r: (r.created_at, r.id), reverse=True)
    seen: set[int] = set()
    page: list[ReviewRow] = []
    for review in merged:
        if review.id in seen:
            continue
        seen.add(review.id)
        page.append(review)
        if len(page) == size:
            break
    return page


def count_open_reviews(db: Session, scope: ReviewScope) -> int:
    """How many open reviews ``scope`` can see (the banner's number); a review is counted once."""
    total = 0
    if scope.owner_user_id is not None:
        total += int(
            db.execute(
                text(
                    "SELECT count(*) FROM speaker_identity_review "
                    "WHERE owner_user_id = :owner AND resolved_at IS NULL"
                ),
                {"owner": scope.owner_user_id},
            ).scalar_one()
        )
    for org_id in scope.organization_ids:
        total += int(
            db.execute(
                text(
                    "SELECT count(*) FROM speaker_identity_review "
                    "WHERE organization_id = :org AND resolved_at IS NULL "
                    "AND owner_user_id IS DISTINCT FROM :owner"
                ),
                {"org": org_id, "owner": scope.owner_user_id},
            ).scalar_one()
        )
    return total


def get_review(db: Session, review_uuid: str) -> ReviewRow | None:
    """One review (open or resolved) by its public uuid; ``None`` when its speaker is gone."""
    row = (
        db.execute(text(_REVIEW_SELECT + " WHERE r.uuid = :uuid"), {"uuid": str(review_uuid)})
        .mappings()
        .first()
    )
    return _review_row(row) if row else None


def resolve_review(
    db: Session, review_id: int, *, resolution: ReviewResolution, user_id: int | None
) -> bool:
    """Close an open review; ``False`` when it was already resolved (the caller answers 409).

    The caller makes the identity change and this update in one commit.
    """
    result = db.execute(
        text(
            "UPDATE speaker_identity_review SET resolved_at = now(), "
            "resolved_by_user_id = :user, resolution = :resolution "
            "WHERE id = :id AND resolved_at IS NULL"
        ),
        {"id": review_id, "user": user_id, "resolution": ReviewResolution(resolution).value},
    )
    return bool(rows_changed(result))
