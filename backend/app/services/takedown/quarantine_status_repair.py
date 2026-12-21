"""Put ``QUARANTINED`` back on files an older direct status write knocked out of it (D-047).

Before every pipeline status write went through ``takedown_service.apply_processing_status``
(issue #824, lane D-007), ten writers assigned ``MediaFile.status`` directly: retry reset,
orphan restart and mark, unconfirmed cancel, URL staging, transcript re-import, upload onto an
existing row, presigned complete and the YouTube DOWNLOADING/PENDING writes. On a quarantined
file each replaced ``QUARANTINED`` with its own status. Access was never affected (it is gated by
``is_quarantined``), but ``release_file`` restores ``pre_quarantine_status`` only when the status
still reads ``QUARANTINED``, so such a file lost its recorded status on release, and every later
guarded write went to ``pre_quarantine_status`` while the shown status stayed frozen.

The repair shows ``QUARANTINED`` again. A recorded ``pre_quarantine_status`` wins (the takedown
wrote it, or a later guarded write did); a row with none records the status it showed, so release
restores something real instead of the ``COMPLETED`` fallback. It never clears a takedown flag,
never touches a file that is not quarantined, and nothing can drift again (the status-write guard
``scripts/guards/check_status_writes.py`` holds every writer to the state machine).

Delivered as an idempotent startup pass (``app.startup.maintenance``), not an Alembic data
revision, for the reason ``services/tags/tag_tenant_repair`` gives: parallel branches each add
revisions, and a new one here would fork the ``down_revision`` chain at merge. The write is the
takedown state machine's own transition (``takedown_service.restore_quarantined_display``). Once
the data is clean a pass is one indexed read that finds nothing.
"""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from app.services.takedown.quarantined_file_queries import drifted_quarantined_files
from app.services.takedown.takedown_service import restore_quarantined_display

logger = logging.getLogger(__name__)

#: Rows read, locked, repaired and committed per batch.
BATCH_SIZE = 200


def repair_quarantine_status(db: Session, *, batch_size: int = BATCH_SIZE) -> list[int]:
    """Show ``QUARANTINED`` again on every quarantined file showing another status; commits.

    Reads in id-ordered batches locked ``FOR UPDATE`` (``drifted_quarantined_files``) and
    commits each one, so a concurrent release waits for the batch rather than being
    overwritten, and no batch holds more than ``batch_size`` rows or locks.

    Returns:
        The ids of the files it changed (empty once the data is clean).
    """
    repaired: list[int] = []
    after_id = 0
    while True:
        batch = drifted_quarantined_files(db, after_id=after_id, limit=batch_size)
        for file in batch:
            restore_quarantined_display(file)
        ids = [int(file.id) for file in batch]
        db.commit()
        repaired.extend(ids)
        if len(batch) < batch_size:
            break
        after_id = ids[-1]
    if repaired:
        logger.warning(
            "Quarantine status repair: %d quarantined file(s) showed another status and show "
            "QUARANTINED again (ids %s)",
            len(repaired),
            repaired,
        )
    return repaired
