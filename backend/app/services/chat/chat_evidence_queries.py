"""Reads behind the chat evidence path: scope maps, masking plans, language scope, expansion.

One statement per function, the session first, nothing commits.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.chat import ChatConversation
from app.models.file_facts import FileFacts
from app.models.media import MediaFile
from app.models.transcript_segment import TranscriptSegment
from app.services.files.file_availability import available_pred

#: The six file columns the masking gate reads (``uncovered_detectors`` reads the coverage and
#: language by label; the owner and tenant feed the strictest-wins policy union).
_SCAN_COLUMNS = (
    MediaFile.id,
    MediaFile.redaction_status,
    MediaFile.redaction_coverage,
    MediaFile.language,
    MediaFile.user_id,
    MediaFile.organization_id,
)


def scope_map_rows(db: Session, file_uuids: Collection[str], *, use_summaries: bool) -> list[Any]:
    """``(id, uuid, title, digest[, source_fingerprint, summary_status, summary_data])`` per file.

    Files without a ``file_facts`` row are included (NULL digest); unavailable files are not.
    The summary columns are read only when ``use_summaries`` is set.
    """
    columns: list[Any] = [MediaFile.id, MediaFile.uuid, MediaFile.title, FileFacts.digest]
    if use_summaries:
        columns += [FileFacts.source_fingerprint, MediaFile.summary_status, MediaFile.summary_data]
    return list(
        db.execute(
            select(*columns)
            .select_from(MediaFile)
            .outerjoin(FileFacts, FileFacts.media_file_id == MediaFile.id)
            .where(MediaFile.uuid.in_(list(file_uuids)), available_pred())
            .order_by(MediaFile.id)
        ).all()
    )


def facts_and_keyphrases(db: Session, file_ids: Collection[int]) -> list[Any]:
    """``(media_file_id, facts, keyphrases)`` of the files that have a ``file_facts`` row."""
    return list(
        db.execute(
            select(FileFacts.media_file_id, FileFacts.facts, FileFacts.keyphrases)
            .where(FileFacts.media_file_id.in_(list(file_ids)))
            .order_by(FileFacts.media_file_id)
        ).all()
    )


def digests_by_file(db: Session, file_ids: Collection[int]) -> dict[int, Any]:
    """``{media_file_id: digest}`` for the files that have a ``file_facts`` row."""
    rows = db.execute(
        select(FileFacts.media_file_id, FileFacts.digest).where(
            FileFacts.media_file_id.in_(set(file_ids))
        )
    ).all()
    return {int(file_id): digest for file_id, digest in rows}


def scan_row(db: Session, file_id: int) -> Any | None:
    """The masking gate's six columns of one file, or ``None``."""
    return db.execute(select(*_SCAN_COLUMNS).where(MediaFile.id == file_id)).first()


def scan_rows_by_file(db: Session, file_ids: Collection[int]) -> dict[int, Any]:
    """:func:`scan_row` for many files in ONE statement, keyed by file id."""
    rows = db.execute(select(*_SCAN_COLUMNS).where(MediaFile.id.in_(set(file_ids)))).all()
    return {int(row.id): row for row in rows}


def segments_in_window(
    db: Session, file_id: int, start: float, end: float
) -> list[TranscriptSegment]:
    """The file's segments that overlap ``[start, end]``, in reading order."""
    return list(
        db.scalars(
            select(TranscriptSegment)
            .where(
                TranscriptSegment.media_file_id == file_id,
                TranscriptSegment.end_time >= start,
                TranscriptSegment.start_time <= end,
            )
            .order_by(
                TranscriptSegment.start_time, TranscriptSegment.end_time, TranscriptSegment.id
            )
        ).all()
    )


def segments_by_ids(db: Session, segment_ids: Collection[int]) -> list[TranscriptSegment]:
    """The segments with these ids, in reading order."""
    return list(
        db.scalars(
            select(TranscriptSegment)
            .where(TranscriptSegment.id.in_(list(segment_ids)))
            .order_by(
                TranscriptSegment.start_time, TranscriptSegment.end_time, TranscriptSegment.id
            )
        ).all()
    )


def languages_of_files(db: Session, file_uuids: Collection[Any]) -> list[str | None]:
    """The ``language`` of each file with one of these uuids (NULL when undetected)."""
    return list(
        db.scalars(select(MediaFile.language).where(MediaFile.uuid.in_(list(file_uuids)))).all()
    )


def get_conversation(db: Session, conversation_id: int) -> ChatConversation | None:
    """The conversation row, or ``None`` when it was deleted."""
    return db.get(ChatConversation, conversation_id)
