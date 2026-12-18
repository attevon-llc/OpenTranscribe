"""Which completed files still wait for search indexing: the sweep's read and the gauge's count.

One statement per function, the session first, nothing commits. ``never_attempted_since`` is the
lookback cutoff the caller computed (``index_retry``), so a repository never reads settings.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import and_
from sqlalchemy import exists
from sqlalchemy import func
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.task import Task
from app.models.transcript_segment import TranscriptSegment

SEARCH_INDEXING_TASK_TYPE = "search_indexing"


def latest_index_status() -> Any:
    """Subquery ``(media_file_id, status)`` of each file's most recently updated indexing row.

    One ``DISTINCT ON (media_file_id)`` pass over the ``search_indexing`` rows, outer-joined by
    the callers (``completed_with_transcript``). It used to be a scalar subquery correlated to
    ``media_file`` and referenced twice per query, which PostgreSQL ran as two SubPlans per
    file (EXPLAIN: 20,000 + 10,108 loops on a 30,000-file library). A file with no row has a
    NULL ``status`` after the outer join. Ordering is the old ``ORDER BY ... LIMIT 1``'s.
    """
    return (
        select(Task.media_file_id, Task.status)
        .where(Task.task_type == SEARCH_INDEXING_TASK_TYPE, Task.media_file_id.is_not(None))
        .distinct(Task.media_file_id)
        .order_by(
            Task.media_file_id,
            func.coalesce(Task.updated_at, Task.created_at).desc(),
            Task.created_at.desc(),
        )
        .subquery("latest_index")
    )


def never_attempted(latest: Any, since: datetime) -> Any:
    """Completed since ``since``, with no indexing row at all.

    Bounded by the lookback so enabling the sweep on an existing library does not re-index
    every file that predates the task rows; ``search_index_maintenance`` covers those.
    """
    return and_(
        latest.is_(None),
        func.coalesce(MediaFile.completed_at, MediaFile.upload_time) >= since,
    )


def _completed_with_transcript(db: Session, latest: Any, *columns: Any) -> Any:
    """Completed files with a transcript, outer-joined to their latest indexing row."""
    has_segments = exists(
        select(TranscriptSegment.id).where(TranscriptSegment.media_file_id == MediaFile.id)
    )
    return (
        db.query(*columns)
        .select_from(MediaFile)
        .outerjoin(latest, latest.c.media_file_id == MediaFile.id)
        .filter(MediaFile.status == FileStatus.COMPLETED, has_segments)
    )


def files_awaiting_reindex(
    db: Session, *, limit: int, never_attempted_since: datetime
) -> list[tuple[int, str, int]]:
    """``(file_id, file_uuid, user_id)`` of files whose indexing failed or never ran, by id."""
    latest = latest_index_status()
    rows = (
        _completed_with_transcript(db, latest, MediaFile.id, MediaFile.uuid, MediaFile.user_id)
        .filter(
            or_(
                latest.c.status == "failed", never_attempted(latest.c.status, never_attempted_since)
            )
        )
        .order_by(MediaFile.id)
        .limit(limit)
        .all()
    )
    return [(int(r[0]), str(r[1]), int(r[2])) for r in rows]


def count_awaiting_index(db: Session, *, never_attempted_since: datetime) -> int:
    """How many completed files are failed, retrying, waiting for the embedder or never indexed."""
    latest = latest_index_status()
    return (
        _completed_with_transcript(db, latest, func.count(MediaFile.id))
        .filter(
            or_(
                latest.c.status.in_(("failed", "pending", "in_progress", "waiting")),
                never_attempted(latest.c.status, never_attempted_since),
            )
        )
        .scalar()
        or 0
    )
