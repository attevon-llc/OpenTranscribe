"""SQL behind ``label_reindex``: the files a voiceprint names, the pending record, the label rows.

The repository layer of the label resync: helpers take the session first and never commit (the
caller owns the transaction, including the row lock :func:`lock_setting` takes). Plans are pinned
by ``tests/unit/privacy/test_privacy_sql_plans.py``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from typing import Any

from sqlalchemy import Row
from sqlalchemy import exists
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.system_settings import SystemSettings
from app.models.transcript_segment import TranscriptSegment
from app.models.user import User
from app.utils.speaker_identity_source import MACHINE_IDENTITY_SOURCES
from app.utils.speaker_labels import DEFAULT_SUGGESTION_CONFIDENCE_THRESHOLD
from app.utils.speaker_name_rules import EMBEDDING_SUGGESTION_SOURCES

if TYPE_CHECKING:
    from collections.abc import Collection

    from sqlalchemy.orm import Session

    from app.services.privacy.label_reindex import ResyncScope


def files_labelled_by_voiceprints(
    db: Session, scope: ResyncScope, *, after_id: int = 0, limit: int
) -> list[tuple[int, str, int]]:
    """``(id, uuid, owner)`` of completed files with a speaker a voiceprint names, in id order.

    A file is affected when a speaker's ``identity_source`` is a voiceprint one, or when a
    voiceprint SUGGESTION decides the label (a speaker with no name of its own).

    Args:
        db: Session, read only.
        scope: Which files to consider.
        after_id: Return only files with a larger id (the page cursor).
        limit: Page size.
    """
    voice_named = exists().where(
        Speaker.media_file_id == MediaFile.id,
        or_(
            Speaker.identity_source.in_(sorted(MACHINE_IDENTITY_SOURCES)),
            (
                Speaker.suggestion_source.in_(sorted(EMBEDDING_SUGGESTION_SOURCES))
                & Speaker.suggested_name.isnot(None)
                & (Speaker.suggested_name != "")
                & (Speaker.confidence >= DEFAULT_SUGGESTION_CONFIDENCE_THRESHOLD)
                & or_(Speaker.display_name.is_(None), Speaker.display_name == "")
            ),
        ),
    )
    query = db.query(MediaFile.id, MediaFile.uuid, MediaFile.user_id).filter(
        MediaFile.status == FileStatus.COMPLETED, MediaFile.id > after_id, voice_named
    )
    if scope.kind == "user":
        query = query.filter(MediaFile.user_id == scope.user_id)
    elif scope.kind == "organization":
        query = query.filter(MediaFile.organization_id == scope.organization_id)
    return [
        (int(r[0]), str(r[1]), int(r[2])) for r in query.order_by(MediaFile.id).limit(limit).all()
    ]


def lock_setting(db: Session, key: str, empty_value: str, description: str) -> SystemSettings:
    """The ``system_settings`` row of ``key``, created with ``empty_value`` if absent and locked.

    ``INSERT ... ON CONFLICT DO NOTHING`` on the unique ``key``, then ``SELECT ... FOR UPDATE``:
    the lock lasts until the caller commits.
    """
    db.execute(
        pg_insert(SystemSettings)
        .values(key=key, value=empty_value, description=description)
        .on_conflict_do_nothing(index_elements=[SystemSettings.key])
    )
    return db.execute(
        select(SystemSettings).where(SystemSettings.key == key).with_for_update()
    ).scalar_one()


def setting_value(db: Session, key: str) -> str | None:
    """The stored value of one ``system_settings`` row (unique key), or None."""
    value: str | None = db.execute(
        select(SystemSettings.value).where(SystemSettings.key == key)
    ).scalar_one_or_none()
    return value


def user_email(db: Session, user_id: int) -> str | None:
    """A user's email (primary key), or None."""
    email: str | None = db.execute(
        select(User.email).where(User.id == user_id)
    ).scalar_one_or_none()
    return email


def speaker_label_rows(db: Session, file_ids: Collection[int]) -> list[Row[Any]]:
    """The label columns of every speaker of these files that has transcript segments."""
    has_segments = exists().where(TranscriptSegment.speaker_id == Speaker.id)
    return (
        db.query(
            Speaker.media_file_id,
            Speaker.name,
            Speaker.display_name,
            Speaker.suggested_name,
            Speaker.confidence,
            Speaker.suggestion_source,
            Speaker.identity_source,
        )
        .filter(Speaker.media_file_id.in_(file_ids), has_segments)
        .all()
    )
