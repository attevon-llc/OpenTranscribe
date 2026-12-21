"""The startup statements over every quarantined file.

``quarantined_files`` feeds the issue #907 revocation-tag backfill: ``app/startup/maintenance.py``
snapshots these rows and closes its session before any storage call.
``drifted_quarantined_files`` feeds the D-047 status repair and ``quarantined_among`` the
lost-task replay (``quarantine_status_repair``).
Quarantine is rare (an open takedown at upgrade time), and both are served by the partial
takedown review index ``ix_media_file_takedown_review`` (``WHERE is_quarantined OR legal_hold``,
``app/db/list_indexes.py``). Plan-tested in
``tests/unit/takedown/test_quarantined_file_query_plans.py``. Never commits.
"""

from __future__ import annotations

from collections.abc import Collection

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.services.takedown.takedown_processing_hold import under_takedown_pred


def quarantined_files(db: Session) -> list[MediaFile]:
    """Every file currently quarantined.

    The bare column (``WHERE is_quarantined``), not ``IS TRUE``: PostgreSQL proves the partial
    index's ``is_quarantined OR legal_hold`` from the former only, so ``IS TRUE`` read every
    file since v501 dropped the narrow ``ix_media_file_is_quarantined``. ``NULL`` is excluded
    either way.
    """
    return db.query(MediaFile).filter(MediaFile.is_quarantined).all()


def drifted_quarantined_files(db: Session, *, after_id: int, limit: int) -> list[MediaFile]:
    """Up to ``limit`` quarantined files showing another status than ``QUARANTINED``, by id.

    The D-047 repair's read, keyset paged on the primary key after ``after_id``. Locked
    ``FOR UPDATE`` until the caller commits: a release (which locks the row the same way)
    waits for the repair instead of being overwritten by it, and a row released before the
    lock was taken no longer matches (PostgreSQL re-checks the WHERE on the row it locks).
    The bare column, as in :func:`quarantined_files`, so the partial index serves it.
    """
    return (
        db.query(MediaFile)
        .filter(
            under_takedown_pred(),
            MediaFile.status != FileStatus.QUARANTINED,
            MediaFile.id > after_id,
        )
        .order_by(MediaFile.id)
        .limit(limit)
        .with_for_update()
        .all()
    )


def quarantined_among(db: Session, file_uuids: Collection[str]) -> set[str]:
    """The uuids among ``file_uuids`` whose file is quarantined, in one statement.

    Read by the lost-task replay (``jobs.lost_task_reclaim``) before it re-sends LLM work.
    Served by the unique ``media_file.uuid`` index.
    """
    if not file_uuids:
        return set()
    rows = db.scalars(
        select(MediaFile.uuid).where(MediaFile.uuid.in_(list(file_uuids)), under_takedown_pred())
    )
    return {str(file_uuid) for file_uuid in rows}
