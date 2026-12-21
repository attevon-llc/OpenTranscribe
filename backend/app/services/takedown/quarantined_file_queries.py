"""The startup statements over every quarantined file.

``quarantined_files`` feeds the issue #907 revocation-tag backfill: ``app/startup/maintenance.py``
snapshots these rows and closes its session before any storage call.
``drifted_quarantined_files`` feeds the D-047 status repair (``quarantine_status_repair``).
Quarantine is rare (an open takedown at upgrade time), and both are served by the partial
takedown review index ``ix_media_file_takedown_review`` (``WHERE is_quarantined OR legal_hold``,
``app/db/list_indexes.py``). Plan-tested in
``tests/unit/takedown/test_quarantined_file_query_plans.py``. Never commits.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.enums import FileStatus
from app.models.media import MediaFile


def quarantined_files(db: Session) -> list[MediaFile]:
    """Every file currently quarantined.

    The bare column (``WHERE is_quarantined``), not ``IS TRUE``: PostgreSQL proves the partial
    index's ``is_quarantined OR legal_hold`` from the former only, so ``IS TRUE`` read every
    file since v501 dropped the narrow ``ix_media_file_is_quarantined``. ``NULL`` is excluded
    either way.
    """
    return db.query(MediaFile).filter(MediaFile.is_quarantined).all()


def drifted_quarantined_files(db: Session) -> list[MediaFile]:
    """Every quarantined file that shows another status than ``QUARANTINED`` (the D-047 repair).

    The bare column, as in :func:`quarantined_files`, so the partial index serves it. Normally
    no row: only a file quarantined while an older direct status write ran can match.
    """
    return (
        db.query(MediaFile)
        .filter(MediaFile.is_quarantined, MediaFile.status != FileStatus.QUARANTINED)
        .all()
    )
