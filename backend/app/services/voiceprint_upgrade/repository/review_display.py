"""Reads the review queue's API needs beyond the queue itself: display rows, cursor, the speaker.

The review list returns uuids only (``reviews.ReviewRow``); what a person sees (the speaker's
label, the file title, the profile names) is read here for a whole page in ONE statement, and
withheld by the service through the privacy helpers. Nothing here commits.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models.speaker import Speaker
from app.services.voiceprint_upgrade.repository.reviews import ReviewCursor


@dataclass(frozen=True)
class ReviewDisplayRow:
    """The speaker, file and profile columns one review row shows (before redaction).

    The speaker columns are the ones ``canonical_speaker_label_for_row`` and the privacy
    helpers read on a columns-only row.
    """

    review_id: int
    speaker_id: int
    name: str | None
    display_name: str | None
    suggested_name: str | None
    suggestion_source: str | None
    confidence: float | None
    verified: bool
    identity_source: str | None
    media_file_id: int
    profile_id: int | None
    current_profile_uuid: str | None
    current_profile_name: str | None
    candidate_profile_name: str | None
    file_title: str | None
    file_user_id: int
    file_organization_id: int | None


_DISPLAY = """
    SELECT r.id AS review_id, sp.id AS speaker_id, sp.name, sp.display_name, sp.suggested_name,
           sp.suggestion_source, sp.confidence, sp.verified, sp.identity_source,
           sp.media_file_id, sp.profile_id, cp.uuid AS current_profile_uuid,
           cp.name AS current_profile_name, kp.name AS candidate_profile_name,
           COALESCE(mf.title, mf.filename) AS file_title, mf.user_id AS file_user_id,
           mf.organization_id AS file_organization_id
    FROM speaker_identity_review r
    JOIN speaker sp ON sp.id = r.speaker_id
    JOIN media_file mf ON mf.id = r.media_file_id
    LEFT JOIN speaker_profile cp ON cp.id = sp.profile_id
    LEFT JOIN speaker_profile kp ON kp.id = r.candidate_profile_id
    WHERE r.id = ANY(:ids)
"""


def review_display_rows(db: Session, review_ids: Sequence[int]) -> dict[int, ReviewDisplayRow]:
    """Display columns of a page of reviews, keyed by review id (one statement for the page).

    ``current_profile_*`` is the speaker's LIVE link, not the one the review recorded: a person
    who relinked the speaker since sees what they are now answering about.
    """
    ids = sorted({int(i) for i in review_ids})
    if not ids:
        return {}
    rows = db.execute(text(_DISPLAY), {"ids": ids}).mappings().all()
    out: dict[int, ReviewDisplayRow] = {}
    for row in rows:
        data = dict(row)
        if data["current_profile_uuid"] is not None:
            data["current_profile_uuid"] = str(data["current_profile_uuid"])
        data["verified"] = bool(data["verified"])
        out[int(data["review_id"])] = ReviewDisplayRow(**data)
    return out


def review_position(db: Session, review_uuid: str) -> ReviewCursor | None:
    """The keyset position of a review (the list's cursor is the last row's uuid)."""
    row = db.execute(
        text("SELECT created_at, id FROM speaker_identity_review WHERE uuid = CAST(:u AS uuid)"),
        {"u": str(review_uuid)},
    ).first()
    return ReviewCursor(row[0], int(row[1])) if row else None


def speaker_for_review(db: Session, speaker_id: int) -> Speaker | None:
    """The speaker ORM row a review action changes (the identity helpers work on the row)."""
    return db.get(Speaker, int(speaker_id))


def profile_organization(db: Session, profile_id: int) -> tuple[bool, int | None]:
    """``(exists, organization_id)`` of a profile: a candidate must still be of the file's tenant."""
    row = db.execute(
        text("SELECT organization_id FROM speaker_profile WHERE id = :p"), {"p": int(profile_id)}
    ).first()
    return (False, None) if row is None else (True, row[0])
