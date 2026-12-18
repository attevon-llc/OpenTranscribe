"""The statements of the voiceprint retention sweep: the repository layer.

Every function takes the task's ``Session`` first and none commits. The candidate read is a
keyset page on ``(upload_time, id)``; the other two are keyed batch reads for one page of files.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime

from sqlalchemy import ColumnElement
from sqlalchemy import and_
from sqlalchemy import exists
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.sql.expression import Exists

from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile


def _fresh_linked_profile(cutoff: datetime) -> Exists:
    """EXISTS a speaker of the file linked to a profile used on/after the cutoff (or never stamped)."""
    return exists(
        select(Speaker.id)
        .join(SpeakerProfile, SpeakerProfile.id == Speaker.profile_id)
        .where(
            Speaker.media_file_id == MediaFile.id,
            or_(
                SpeakerProfile.last_interaction_at.is_(None),
                SpeakerProfile.last_interaction_at >= cutoff,
            ),
        )
    )


def candidate_page(
    db: Session,
    cutoff: datetime,
    limit: int,
    after: tuple[datetime, int] | None,
    unfrozen: ColumnElement[bool],
) -> list[tuple[int, datetime]]:
    """``(id, upload_time)`` of files meeting the Postgres half of the rule, oldest first.

    ``after`` is a keyset cursor ``(upload_time, id)``: only files strictly later in the
    ``(upload_time, id)`` order are returned. ``unfrozen`` is the caller's legal-hold predicate.
    """
    conditions = [
        MediaFile.upload_time.is_not(None),
        MediaFile.upload_time < cutoff,
        unfrozen,
        exists(select(Speaker.id).where(Speaker.media_file_id == MediaFile.id)),
        ~_fresh_linked_profile(cutoff),
    ]
    if after is not None:
        after_time, after_id = after
        conditions.append(
            or_(
                MediaFile.upload_time > after_time,
                and_(MediaFile.upload_time == after_time, MediaFile.id > after_id),
            )
        )
    rows = db.execute(
        select(MediaFile.id, MediaFile.upload_time)
        .where(and_(*conditions))
        .order_by(MediaFile.upload_time, MediaFile.id)
        .limit(limit)
    ).all()
    return [(int(r[0]), r[1]) for r in rows]


def speaker_files_by_uuid(db: Session, file_ids: Collection[int]) -> dict[str, int]:
    """``{speaker uuid: file id}`` for every speaker of the given files, in one statement."""
    return {
        str(u): int(f)
        for u, f in db.execute(
            select(Speaker.uuid, Speaker.media_file_id).where(
                Speaker.media_file_id.in_(list(file_ids))
            )
        )
    }


def stale_profile_uuids(db: Session, cutoff: datetime, file_ids: Collection[int]) -> list[str]:
    """Uuids of the profiles not used since ``cutoff`` all of whose speakers are in ``file_ids``."""
    ids = list(file_ids)
    other_speaker = exists(
        select(Speaker.id).where(
            Speaker.profile_id == SpeakerProfile.id, Speaker.media_file_id.not_in(ids)
        )
    )
    in_batch = exists(
        select(Speaker.id).where(
            Speaker.profile_id == SpeakerProfile.id, Speaker.media_file_id.in_(ids)
        )
    )
    rows = db.execute(
        select(SpeakerProfile.uuid).where(
            SpeakerProfile.last_interaction_at < cutoff, in_batch, ~other_speaker
        )
    ).all()
    return sorted(str(r[0]) for r in rows)
