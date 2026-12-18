"""Statements behind the redaction policy, the masked-media plan and the scan hand-off.

One statement per function, the session first, nothing commits (the caller does).
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

import sqlalchemy as sa
from sqlalchemy import select
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.models.prompt import UserSetting
from app.models.transcript_segment import TranscriptSegment


def user_setting_values(db: Session, user_id: int, keys: Collection[str]) -> dict[str, str]:
    """``{setting_key: setting_value}`` of the user's rows under ``keys``."""
    rows = db.execute(
        select(UserSetting.setting_key, UserSetting.setting_value).where(
            UserSetting.user_id == user_id, UserSetting.setting_key.in_(list(keys))
        )
    ).all()
    return {str(key): str(value) for key, value in rows}


def distinct_user_setting_values(db: Session, key: str) -> list[str | None]:
    """The distinct values any user stored under ``key`` (one row per value, not per user)."""
    return list(
        db.scalars(
            select(UserSetting.setting_value).where(UserSetting.setting_key == key).distinct()
        )
    )


def span_segment_rows(db: Session, file_id: int) -> list[Any]:
    """``(start, end, text, words, redactions)`` of the file's segments that carry cached spans."""
    return list(
        db.execute(
            select(
                TranscriptSegment.start_time,
                TranscriptSegment.end_time,
                TranscriptSegment.text,
                TranscriptSegment.words,
                TranscriptSegment.redactions,
            )
            .where(
                TranscriptSegment.media_file_id == file_id,
                TranscriptSegment.redactions.isnot(None),
                TranscriptSegment.redactions != sa.cast(sa.literal("[]"), JSONB),
            )
            .order_by(
                TranscriptSegment.start_time, TranscriptSegment.end_time, TranscriptSegment.id
            )
        ).all()
    )


def get_media_file(db: Session, file_id: int) -> MediaFile | None:
    """The file row, or ``None``."""
    return db.get(MediaFile, file_id)


def write_scan_result(
    db: Session, file_id: int, processing_status: str, values: dict[str, Any]
) -> bool:
    """Write ``values`` if the file is still in ``processing_status``; no commit.

    Returns:
        Whether the row was still in that status.
    """
    result = db.execute(
        update(MediaFile)
        .where(MediaFile.id == file_id, MediaFile.redaction_status == processing_status)
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    return bool(getattr(result, "rowcount", 0))
