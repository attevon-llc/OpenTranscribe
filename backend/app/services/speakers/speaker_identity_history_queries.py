"""Statements behind the speaker identity history. Functions take a ``Session``; none commits."""

from __future__ import annotations

from collections.abc import Collection
from typing import TYPE_CHECKING
from typing import Any

from sqlalchemy import bindparam
from sqlalchemy import delete
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.types import Integer

from app.models.media import MediaFile
from app.models.speaker import SpeakerProfile
from app.models.speaker_identity_event import PURGE_SWITCH
from app.models.speaker_identity_event import SpeakerIdentityEvent

if TYPE_CHECKING:
    from sqlalchemy.orm import Session
    from sqlalchemy.sql import Select


_BULK_INSERT = text(
    """
    INSERT INTO speaker_identity_event
        (uuid, speaker_id, organization_id, kind, actor_kind, actor_user_id, origin, voiceprint,
         detail, created_at)
    SELECT gen_random_uuid(), s.id, s.organization_id, :kind,
           CASE WHEN CAST(:user_id AS integer) IS NULL THEN 'system' ELSE 'user' END,
           CAST(:user_id AS integer), :origin, false, :detail, now()
    FROM speaker s WHERE s.id = ANY(:ids)
    """
).bindparams(
    bindparam("ids", type_=ARRAY(Integer)),
    bindparam("detail", type_=JSONB(none_as_null=True)),
)


def insert_bulk_events(
    db: Session,
    speaker_ids: list[int],
    *,
    kind: str,
    user_id: int | None,
    origin: str | None,
    detail: dict[str, Any],
) -> int:
    """Append one history row per speaker id in one statement; returns the rows written."""
    result = db.execute(
        _BULK_INSERT,
        {
            "ids": speaker_ids,
            "kind": kind,
            "user_id": user_id,
            "origin": origin,
            "detail": detail,
        },
    )
    return int(getattr(result, "rowcount", 0) or 0)


def delete_voiceprint_events(db: Session, speaker_ids: Select[Any]) -> int:
    """Delete the ``voiceprint`` history rows of the speakers a ``SELECT speaker.id`` names.

    The append-only guard is lifted for this transaction only (``set_config(..., true)``) and
    the previous value put back right after.
    """
    previous = db.execute(
        text("SELECT coalesce(current_setting(:name, true), '')"), {"name": PURGE_SWITCH}
    ).scalar_one()
    db.execute(text("SELECT set_config(:name, 'on', true)"), {"name": PURGE_SWITCH})
    # A failed DELETE aborts the transaction, and the LOCAL setting ends with it.
    result = db.execute(
        delete(SpeakerIdentityEvent).where(
            SpeakerIdentityEvent.voiceprint.is_(True),
            SpeakerIdentityEvent.speaker_id.in_(speaker_ids),
        )
    )
    db.execute(
        text("SELECT set_config(:name, :value, true)"), {"name": PURGE_SWITCH, "value": previous}
    )
    return int(getattr(result, "rowcount", 0) or 0)


def profile_refs(db: Session, profile_ids: Collection[int]) -> dict[int, dict[str, Any]]:
    """``profile_id`` -> ``{"uuid", "name"}`` for each of these profiles that still exists."""
    rows = (
        db.query(SpeakerProfile.id, SpeakerProfile.uuid, SpeakerProfile.name)
        .filter(SpeakerProfile.id.in_(list(profile_ids)))
        .all()
    )
    return {int(r[0]): {"uuid": str(r[1]), "name": r[2]} for r in rows}


def recent_events(
    db: Session, speaker_id: int, *, include_voiceprint: bool, limit: int
) -> list[SpeakerIdentityEvent]:
    """The speaker's newest history rows (``voiceprint`` rows only when asked for)."""
    query = db.query(SpeakerIdentityEvent).filter(SpeakerIdentityEvent.speaker_id == speaker_id)
    if not include_voiceprint:
        query = query.filter(SpeakerIdentityEvent.voiceprint.is_(False))
    return (
        query.order_by(SpeakerIdentityEvent.created_at.desc(), SpeakerIdentityEvent.id.desc())
        .limit(limit)
        .all()
    )


def file_owner_row(db: Session, media_file_id: int) -> tuple[Any, Any, Any]:
    """``(owner id, organization id, uuid)`` of a file; raises if it is gone."""
    row = (
        db.query(MediaFile.user_id, MediaFile.organization_id, MediaFile.uuid)
        .filter(MediaFile.id == media_file_id)
        .one()
    )
    return row[0], row[1], row[2]
