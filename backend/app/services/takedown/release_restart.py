"""Start a file its release restores to PENDING when nothing is queued for it (D-046, R3).

While a file is quarantined no automatic retry dispatches it (``schedule_file_retry`` defers,
a failing or lost run is parked), and the file is left PENDING, recorded in
``pre_quarantine_status``. ``release_file`` restores that PENDING but dispatches nothing, and no
sweep restarts a PENDING file whose runs have failed: the health check would turn it into ERROR
with no reason. So the release starts it, once, through the same retry door the sweeps use.

A PENDING file with a run still pending or in progress is already queued and is left alone.
"""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from app.core.enums import FileStatus
from app.db.session_utils import end_read_transaction
from app.models.media import MediaFile
from app.services.jobs.task_row_queries import active_task_count

logger = logging.getLogger(__name__)


def restart_if_left_pending(db: Session, file: MediaFile) -> bool:
    """Dispatch a just-released ``file`` that shows PENDING with no run queued.

    Returns:
        True when a retry was dispatched.
    """
    if file.is_quarantined or file.status != FileStatus.PENDING:
        return False
    file_id = int(file.id)
    if active_task_count(db, file_id):
        return False
    # The dispatch opens sessions of its own; give this one's connection back first.
    end_read_transaction(db)
    from app.services.jobs.task_recovery_service import task_recovery_service

    started = task_recovery_service.schedule_file_retry(file_id)
    logger.info(f"File {file_id} released while PENDING with no run queued; restart: {started}")
    return started
