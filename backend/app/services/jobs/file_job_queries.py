"""Reads and deletes of media-file rows for the job services (detection, recovery, retry).

One statement per function, the session first, nothing commits.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger
from sqlalchemy import case
from sqlalchemy import func
from sqlalchemy import or_
from sqlalchemy.orm import Session
from sqlalchemy.orm import load_only
from sqlalchemy.orm import selectinload

from app.core.enums import FileStatus
from app.core.tenancy import OrgScope
from app.models.analytics import Analytics
from app.models.media import MediaFile
from app.models.media import exclude_open_live_files
from app.models.speaker import Speaker
from app.models.task import Task
from app.models.topic import TopicSuggestion
from app.models.transcript_segment import TranscriptSegment
from app.utils.db_helpers import owned_in_tenant

#: A URL import still downloading or being processed.
IN_FLIGHT_URL_STATUSES = (
    FileStatus.PENDING,
    FileStatus.QUEUED,
    FileStatus.DOWNLOADING,
    FileStatus.PROCESSING,
)


def get_media_file(db: Session, file_id: int) -> MediaFile | None:
    """One media file by primary key, or None."""
    return db.query(MediaFile).filter(MediaFile.id == file_id).first()


def media_files_by_id(db: Session, file_ids: Collection[int]) -> dict[int, MediaFile]:
    """The media files with these ids, in one query."""
    if not file_ids:
        return {}
    rows = db.query(MediaFile).filter(MediaFile.id.in_(file_ids)).all()
    return {int(row.id): row for row in rows}


def count_active_url_imports(db: Session, user_id: int, excluding_file_id: int | None) -> int:
    """How many of a user's URL imports are still downloading or processing."""
    query = db.query(func.count(MediaFile.id)).filter(
        MediaFile.user_id == user_id,
        MediaFile.source_url.isnot(None),
        MediaFile.status.in_(IN_FLIGHT_URL_STATUSES),
    )
    if excluding_file_id is not None:
        query = query.filter(MediaFile.id != excluding_file_id)
    return int(query.scalar() or 0)


def count_files_not_in_statuses(db: Session, file_uuids: Collection[str], statuses: Any) -> int:
    """How many of the files named by uuid are in none of ``statuses``."""
    return int(
        db.query(MediaFile.id)
        .filter(MediaFile.uuid.in_(file_uuids), MediaFile.status.notin_(statuses))
        .count()
    )


# --- stuck-file scan ---------------------------------------------------------------------


def stuck_file_candidates(
    db: Session,
    threshold_time: datetime,
    legal_refusal_category: str,
    file_id: int | None = None,
) -> list[MediaFile]:
    """Files that may be stuck (or the one named): processing, pending, error or orphaned."""
    query = (
        db.query(MediaFile)
        .options(
            load_only(
                MediaFile.id,
                MediaFile.status,
                MediaFile.active_task_id,
                MediaFile.retry_count,
                # Read by apply_processing_status when a SUCCESS is promoted.
                MediaFile.is_quarantined,
            )
        )
        .filter(
            or_(
                # Stuck processing files
                (MediaFile.status == FileStatus.PROCESSING)
                & or_(
                    MediaFile.task_last_update < threshold_time,
                    MediaFile.task_last_update.is_(None),
                ),
                # Stuck pending files
                (MediaFile.status == FileStatus.PENDING) & (MediaFile.upload_time < threshold_time),
                # Failed files (filter retryable ones in Python — needs system settings)
                MediaFile.status == FileStatus.ERROR,
                # Orphaned files
                MediaFile.status == FileStatus.ORPHANED,
            ),
            # A file the legal processing gate refused would only be refused again.
            MediaFile.error_category.is_distinct_from(legal_refusal_category),
            # A live recording belongs to the live sweeper until its session has ended.
            exclude_open_live_files(),
        )
    )
    if file_id is not None:
        return query.filter(MediaFile.id == file_id).all()
    return query.all()


# --- detection ---------------------------------------------------------------------------


def downloading_files(db: Session) -> list[MediaFile]:
    """Every file in DOWNLOADING."""
    return db.query(MediaFile).filter(MediaFile.status == FileStatus.DOWNLOADING).all()


def stranded_playlist_claims(
    db: Session, cutoff: int, due_at_key: str, started_key: str, task_id_key: str
) -> list[MediaFile]:
    """QUEUED playlist placeholders whose claimed download is past due and not started."""
    due_at = MediaFile.metadata_raw[due_at_key].astext.cast(BigInteger)
    started = MediaFile.metadata_raw[started_key]
    # A start stamped before it carried its time (JSON ``true``) reads as long ago.
    started_at = case(
        (func.jsonb_typeof(started) == "number", started.astext.cast(BigInteger)), else_=0
    )
    return (
        db.query(MediaFile)
        .filter(
            MediaFile.status == FileStatus.QUEUED,
            or_(MediaFile.storage_path.is_(None), MediaFile.storage_path == ""),
            MediaFile.metadata_raw.has_key(task_id_key),
            due_at < cutoff,
            or_(~MediaFile.metadata_raw.has_key(started_key), started_at < cutoff),
        )
        .all()
    )


def error_files_with_category(db: Session, category: str) -> list[MediaFile]:
    """Files in ERROR whose stored retry category is ``category``."""
    return (
        db.query(MediaFile)
        .filter(MediaFile.status == FileStatus.ERROR, MediaFile.error_category == category)
        .all()
    )


def error_files_with_categories(db: Session, categories: Collection[str]) -> list[MediaFile]:
    """Files in ERROR with one of these retry categories, oldest failure first."""
    return (
        db.query(MediaFile)
        .filter(MediaFile.status == FileStatus.ERROR, MediaFile.error_category.in_(categories))
        .order_by(MediaFile.completed_at.asc())
        .all()
    )


def processing_or_pending_files(
    db: Session, user_id: int | None, organization_id: OrgScope
) -> list[MediaFile]:
    """PROCESSING / PENDING files (of one user in a tenant, when ``user_id`` is given)."""
    query = db.query(MediaFile)
    if user_id:
        query = query.filter(
            owned_in_tenant(MediaFile, user_id=user_id, organization_id=organization_id)
        )
    return query.filter(
        MediaFile.status.in_([FileStatus.PROCESSING, FileStatus.PENDING]),
        # A live recording belongs to the live sweeper until its session has ended.
        exclude_open_live_files(),
    ).all()


def pending_download_error_files(db: Session, stale_time: datetime) -> list[MediaFile]:
    """PENDING, empty files with no storage object and a recorded error, older than a cutoff."""
    return (
        db.query(MediaFile)
        .filter(
            MediaFile.status == FileStatus.PENDING,
            MediaFile.upload_time < stale_time,
            MediaFile.file_size == 0,
            or_(MediaFile.storage_path.is_(None), MediaFile.storage_path == ""),
            MediaFile.last_error_message.isnot(None),
        )
        .all()
    )


def processing_files_with_stale_update(db: Session, threshold: datetime) -> list[MediaFile]:
    """PROCESSING files with bytes whose ``task_last_update`` is older than ``threshold``."""
    return (
        db.query(MediaFile)
        .filter(
            MediaFile.status == FileStatus.PROCESSING,
            MediaFile.file_size > 0,
            MediaFile.task_last_update < threshold,
            exclude_open_live_files(),
        )
        .all()
    )


def abandoned_file_candidates(
    db: Session, threshold: datetime, *, load_user: bool = False
) -> list[MediaFile]:
    """PROCESSING files with bytes or a URL, never updated or quiet since ``threshold``."""
    query = db.query(MediaFile)
    if load_user:
        query = query.options(selectinload(MediaFile.user))
    return query.filter(
        MediaFile.status == FileStatus.PROCESSING,
        or_(
            MediaFile.file_size > 0,  # Downloaded files
            MediaFile.source_url.isnot(None),  # YouTube download-in-progress files
        ),
        or_(
            MediaFile.task_last_update.is_(None),  # never had a task update
            MediaFile.task_last_update < threshold,  # haven't been touched in 5+ min
        ),
        exclude_open_live_files(),
    ).all()


def stale_pending_files(db: Session, stale_time: datetime) -> list[MediaFile]:
    """PENDING files uploaded before ``stale_time``, owner loaded."""
    return (
        db.query(MediaFile)
        .options(selectinload(MediaFile.user))
        .filter(MediaFile.status == FileStatus.PENDING, MediaFile.upload_time < stale_time)
        .all()
    )


def completed_files_matured(db: Session, cutoff: datetime, limit: int) -> list[Any]:
    """``(id, uuid, user_id, summary_status)`` of COMPLETED files finished before ``cutoff``."""
    return (
        db.query(
            MediaFile.id,
            MediaFile.uuid,
            MediaFile.user_id,
            MediaFile.summary_status,
        )
        .filter(MediaFile.status == FileStatus.COMPLETED, MediaFile.completed_at < cutoff)
        .order_by(MediaFile.completed_at.asc(), MediaFile.id.asc())
        .limit(limit)
        .all()
    )


def file_ids_with_topics(db: Session, file_ids: Collection[int]) -> set[int]:
    """The ids among ``file_ids`` that have a topic suggestion."""
    rows = db.query(TopicSuggestion.media_file_id).filter(
        TopicSuggestion.media_file_id.in_(file_ids)
    )
    return {row[0] for row in rows.all()}


def file_ids_with_analytics(db: Session, file_ids: Collection[int]) -> set[int]:
    """The ids among ``file_ids`` that have an analytics row."""
    rows = db.query(Analytics.media_file_id).filter(Analytics.media_file_id.in_(file_ids))
    return {row[0] for row in rows.all()}


def file_ids_with_llm_speaker_suggestion(db: Session, file_ids: Collection[int]) -> set[int]:
    """The ids among ``file_ids`` with a speaker whose suggestion came from the LLM."""
    rows = db.query(Speaker.media_file_id).filter(
        Speaker.media_file_id.in_(file_ids), Speaker.suggestion_source == "llm_analysis"
    )
    return {row[0] for row in rows.all()}


# --- transcript clearing (retry reset) ----------------------------------------------------


def speaker_ids_of_file(db: Session, file_id: int) -> list[int]:
    """Ids of the speakers of one file."""
    return [int(r[0]) for r in db.query(Speaker.id).filter(Speaker.media_file_id == file_id)]


def delete_transcript_segments(db: Session, file_id: int) -> None:
    """Delete one file's transcript segments."""
    db.query(TranscriptSegment).filter(TranscriptSegment.media_file_id == file_id).delete()


def delete_speakers(db: Session, file_id: int) -> None:
    """Delete one file's speakers."""
    db.query(Speaker).filter(Speaker.media_file_id == file_id).delete()


def delete_analytics(db: Session, file_id: int) -> None:
    """Delete one file's analytics rows."""
    db.query(Analytics).filter(Analytics.media_file_id == file_id).delete()


def delete_task_rows(db: Session, file_id: int) -> None:
    """Delete every task row of one file."""
    db.query(Task).filter(Task.media_file_id == file_id).delete()
