"""One page of the stuck-file listing a caller may see (``GET /files/management/stuck``)."""

from __future__ import annotations

import logging
from datetime import UTC
from datetime import datetime
from datetime import timedelta

from sqlalchemy.orm import Session

from app.core.exceptions import DomainError
from app.core.tenancy import UNSCOPED
from app.core.tenancy import OrgScope
from app.db.keyset import decode_id_cursor
from app.db.keyset import encode_cursor
from app.models.media import MediaFile
from app.schemas.file_management import StuckFile
from app.services.access.platform_bypass import PlatformBypass
from app.services.jobs import stuck_file_queries
from app.services.jobs import stuck_file_recovery
from app.services.system import system_settings_service
from app.services.transcripts.transcript_segment_queries import files_with_transcript
from app.utils.error_classification import ErrorCategory

logger = logging.getLogger(__name__)

#: Files one request examines at most; a request that hits it answers a short page and a cursor.
MAX_EXAMINED_PER_PAGE = 500
#: Files read per statement. Most candidates are stuck, so one batch usually fills a page.
_BATCH = 25


def _stuck_among(db: Session, files: list[MediaFile]) -> set[int]:
    """The ids of the ``files`` that are stuck, read-only, with one transcript read for the batch."""
    states = {
        int(f.id): stuck_file_recovery.celery_task_state(f) for f in files if f.active_task_id
    }
    succeeded = [file_id for file_id, state in states.items() if state == "SUCCESS"]
    transcribed = files_with_transcript(db, succeeded)

    def has_transcript(file: MediaFile) -> bool:
        return int(file.id) in transcribed

    return {
        int(f.id)
        for f in files
        if stuck_file_recovery.is_stuck_state(f, states.get(int(f.id)), has_transcript)
    }


def _record_platform_reads(bypass: PlatformBypass, files: list[MediaFile]) -> list[MediaFile]:
    """Record the platform role's read of each file it reached; a file whose record fails is dropped.

    The listing filters by ``PlatformBypass.reach_criterion``; ``allows`` is what writes the use
    row (and the cross-tenant audit line), so it still runs once per file the page returns.
    """
    if not bypass.user_is_admin:
        return files
    kept: list[MediaFile] = []
    for f in files:
        try:
            bypass.allows(
                org_id=f.organization_id,
                owner_id=f.user_id,
                need="read",
                resource_type="media_file",
                resource_uuid=str(f.uuid),
            )
        except DomainError:
            logger.warning("Dropped file %s from the stuck listing: use not recorded", f.id)
            continue
        kept.append(f)
    return kept


def _as_row(db_file: MediaFile) -> StuckFile:
    return StuckFile(
        uuid=str(db_file.uuid),
        filename=db_file.filename,
        status=db_file.status,
        active_task_id=db_file.active_task_id,
        task_started_at=db_file.task_started_at.isoformat() if db_file.task_started_at else None,
        task_last_update=db_file.task_last_update.isoformat() if db_file.task_last_update else None,
        recovery_attempts=db_file.recovery_attempts,
    )


def list_stuck_files(
    db: Session,
    *,
    bypass: PlatformBypass,
    user_id: int,
    organization_id: OrgScope = UNSCOPED,
    threshold_hours: float,
    limit: int,
    cursor: str | None,
) -> tuple[list[StuckFile], str | None]:
    """Return up to ``limit`` stuck files the caller may read, and the cursor of the next page.

    Readable means the per-file rule of the read surfaces: the caller's own file in the active
    tenant, or any file the platform role reaches, never a trashed one. That test runs inside the
    query, so a page fills with files the caller can see.

    The order is the file's key ascending and the cursor carries the last key examined, so a page
    neither repeats nor skips a file and starts where the last one ended. A request examines at
    most ``MAX_EXAMINED_PER_PAGE`` files; past that it answers what it has with a cursor. Raises
    ``InvalidCursorError`` (a ``ValueError``) for a cursor this module did not make.
    """
    last = decode_id_cursor(cursor) or 0
    threshold_time = datetime.now(UTC) - timedelta(hours=threshold_hours)
    readable = stuck_file_queries.readable_by(bypass, user_id, organization_id)
    ceiling = system_settings_service.retry_count_ceiling(db)

    page: list[MediaFile] = []
    examined = 0
    more = False
    while True:
        want = min(max(limit, _BATCH), MAX_EXAMINED_PER_PAGE - examined)
        # One row more than wanted says whether anything follows without a second statement.
        rows = stuck_file_queries.stuck_candidate_page(
            db,
            threshold_time=threshold_time,
            legal_refusal_category=ErrorCategory.LEGAL_ACCEPTANCE_REQUIRED.value,
            readable=readable,
            retry_ceiling=ceiling,
            after_id=last,
            limit=want + 1,
        )
        batch = rows[:want]
        stuck = _stuck_among(db, batch)
        consumed = 0
        for row in batch:
            consumed += 1
            examined += 1
            last = int(row.id)
            if int(row.id) in stuck:
                page.append(row)
            if len(page) >= limit:
                break
        more = consumed < len(rows)
        if not more or len(page) >= limit or examined >= MAX_EXAMINED_PER_PAGE:
            break

    shown = _record_platform_reads(bypass, page)
    return [_as_row(f) for f in shown], (encode_cursor([last]) if more else None)
