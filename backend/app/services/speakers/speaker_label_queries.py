"""Speaker selections behind labeling, suggestion and gender endpoints.

Each selection is confined to a tenant (``file_ids_in_scope``); the ones that write also skip
files under a legal hold (``unheld_file_ids``). Functions take a ``Session`` and plain
arguments and never commit; the caller owns the transaction.
"""

from collections import defaultdict
from collections.abc import Collection
from typing import Any

from sqlalchemy import exists
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy.engine import Row
from sqlalchemy.orm import Session

from app.core.enums import FileStatus
from app.core.tenancy import OrgScope
from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.transcript_segment import TranscriptSegment
from app.services.access.permission_service import file_ids_in_scope
from app.services.files.file_availability import file_is_available
from app.services.holds.hold_guard import unheld_file_ids
from app.utils.speaker_labels import DEFAULT_SUGGESTION_CONFIDENCE_THRESHOLD
from app.utils.speaker_name_rules import EMBEDDING_SUGGESTION_SOURCES

SUGGESTION_BAND_LOW = 0.5
SUGGESTION_BAND_HIGH = 0.75


def medium_confidence_suggestions(
    db: Session, user_id: int, organization_id: OrgScope, suggested_name: Any
) -> list[Speaker]:
    """Unverified speakers carrying a medium-confidence suggestion for ``suggested_name``."""
    return (
        db.query(Speaker)
        .filter(
            Speaker.user_id == user_id,
            Speaker.media_file_id.in_(file_ids_in_scope(organization_id)),
            Speaker.suggested_name == suggested_name,
            Speaker.confidence >= SUGGESTION_BAND_LOW,
            Speaker.confidence < SUGGESTION_BAND_HIGH,
            Speaker.verified.is_(False),
        )
        .all()
    )


def candidate_speaker_rows(
    db: Session, user_id: int, excluding_speaker_id: int, organization_id: OrgScope
) -> list[Row[Any]]:
    """Id, uuid, name, display name and verified flag of the user's other in-tenant speakers.

    Speakers on a held file are left out: they keep the identity they had when held (no
    auto-applied name, no new suggestion). So are speakers on a file under takedown or in the
    trash: nothing processes such a file.
    """
    return (
        db.query(
            Speaker.id,
            Speaker.uuid,
            Speaker.name,
            Speaker.display_name,
            Speaker.verified,
        )
        .filter(
            Speaker.user_id == user_id,
            Speaker.id != excluding_speaker_id,
            Speaker.media_file_id.in_(file_ids_in_scope(organization_id)),
            Speaker.media_file_id.in_(unheld_file_ids()),
            # No new suggestion on a file under takedown (D-046) or in the trash.
            file_is_available(Speaker.media_file_id),
        )
        .all()
    )


def set_gender_on_profile_speakers(
    db: Session, profile_id: int, user_id: int, organization_id: OrgScope, gender: str
) -> int:
    """Confirm ``gender`` on the user's in-tenant speakers linked to the profile; returns the count.

    Speakers on a held file keep the gender they had when held.
    """
    return (
        db.query(Speaker)
        .filter(
            Speaker.profile_id == profile_id,
            Speaker.user_id == user_id,
            Speaker.media_file_id.in_(file_ids_in_scope(organization_id)),
            Speaker.media_file_id.in_(unheld_file_ids()),
        )
        .update(
            {"predicted_gender": gender, "gender_confirmed_by_user": True},
            synchronize_session="fetch",
        )
    )


def _stale_speaker_clause() -> Any:
    """Speakers whose old canonical label was a non-voiceprint suggestion."""
    return (
        Speaker.suggested_name.isnot(None),
        Speaker.suggested_name != "",
        Speaker.confidence >= DEFAULT_SUGGESTION_CONFIDENCE_THRESHOLD,
        or_(Speaker.display_name.is_(None), Speaker.display_name == ""),
        or_(
            Speaker.suggestion_source.is_(None),
            Speaker.suggestion_source.notin_(sorted(EMBEDDING_SUGGESTION_SOURCES)),
        ),
    )


def files_with_stale_speaker_labels(db: Session, after_id: int, limit: int) -> list[Any]:
    """The next ``limit`` completed files past ``after_id`` with a stale speaker label.

    Returns ``(id, uuid, owner id)`` in id order; a label is stale when it came from a
    non-voiceprint suggestion.
    """
    has_segments = exists(
        select(TranscriptSegment.id).where(TranscriptSegment.media_file_id == MediaFile.id)
    )
    has_stale_speaker = exists(
        select(Speaker.id).where(Speaker.media_file_id == MediaFile.id, *_stale_speaker_clause())
    )
    return (
        db.query(MediaFile.id, MediaFile.uuid, MediaFile.user_id)
        .filter(
            MediaFile.id > after_id,
            MediaFile.status == FileStatus.COMPLETED,
            has_segments,
            has_stale_speaker,
        )
        .order_by(MediaFile.id)
        .limit(limit)
        .all()
    )


def stale_label_speakers_by_file(
    db: Session, media_file_ids: Collection[int]
) -> dict[int, list[Speaker]]:
    """The stale-label speakers of these files, grouped by file id, in one statement."""
    grouped: dict[int, list[Speaker]] = defaultdict(list)
    rows = (
        db.query(Speaker)
        .filter(Speaker.media_file_id.in_(list(media_file_ids)), *_stale_speaker_clause())
        .all()
    )
    for speaker in rows:
        grouped[int(speaker.media_file_id)].append(speaker)
    return grouped
