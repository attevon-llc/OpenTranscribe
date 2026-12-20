"""One page of the stuck-file listing a caller may see (``GET /files/management/stuck``)."""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy.orm import Session

from app.db.keyset import decode_cursor
from app.db.keyset import encode_cursor
from app.models.media import MediaFile
from app.schemas.file_management import StuckFile
from app.services.jobs.stuck_file_recovery import check_for_stuck_files

#: Files examined for access per page; a caller who may see few of them gets a short page and a cursor.
MAX_EXAMINED_PER_PAGE = 500


def list_stuck_files(
    db: Session,
    *,
    readable_file: Callable[[int], MediaFile | None],
    threshold_hours: float,
    limit: int,
    cursor: str | None,
) -> tuple[list[StuckFile], str | None]:
    """Return up to ``limit`` stuck files the caller may read, and the cursor of the next page.

    ``readable_file`` loads a file by key under the caller's access rules and returns None when the
    caller may not read it; such a file is left out of the page.

    The order is the file's key ascending; the cursor carries the last key examined, so a page
    neither repeats nor skips a file. Raises ``InvalidCursorError`` (a ``ValueError``) for a cursor
    this module did not make.
    """
    after = int(decode_cursor(cursor)[0]) if cursor else 0
    ids = sorted(i for i in check_for_stuck_files(db, threshold_hours, repair=False) if i > after)

    page: list[StuckFile] = []
    examined = 0
    last_examined = after
    for file_id in ids:
        if len(page) >= limit or examined >= MAX_EXAMINED_PER_PAGE:
            break
        examined += 1
        last_examined = file_id
        db_file = readable_file(file_id)
        if db_file is None:
            continue
        page.append(
            StuckFile(
                uuid=str(db_file.uuid),
                filename=db_file.filename,
                status=db_file.status,
                active_task_id=db_file.active_task_id,
                task_started_at=db_file.task_started_at.isoformat()
                if db_file.task_started_at
                else None,
                task_last_update=db_file.task_last_update.isoformat()
                if db_file.task_last_update
                else None,
                recovery_attempts=db_file.recovery_attempts,
            )
        )
    more = last_examined < (ids[-1] if ids else after)
    return page, (encode_cursor([last_examined]) if more else None)
