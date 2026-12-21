"""Start a file its release restores to PENDING when nothing is queued for it (D-046, R3).

While a file is quarantined no automatic retry dispatches it (``schedule_file_retry`` defers,
a failing or lost run is parked), and the file is left PENDING, recorded in
``pre_quarantine_status``. ``release_file`` restores that PENDING but dispatches nothing, and no
sweep restarts a PENDING file whose runs have failed: the health check would turn it into ERROR
with no reason. So the release starts it, once, through the same retry door the sweeps use.

A PENDING file with a run still pending or in progress is already queued and is left alone.

A live file whose session ended while it was quarantined was not assembled (``live.assembly_run``
and the re-dispatch sweep leave it alone): the release queues that assembly instead, which writes
the recording and starts the batch pass.

A restore from the trash does the same (owner ruling 2026-12-21): recovery skips a trashed file,
so work that was left PENDING or an assembly that was held back while it sat in the trash starts
when it comes back (``trash_service.restore_files``). A file that is still unavailable (a
release of a trashed file, a restore of a quarantined one) is left alone: the other action
starts it.
"""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from app.core.enums import FileStatus
from app.db.session_utils import end_read_transaction
from app.models.media import MediaFile
from app.services.files.file_availability import is_unavailable
from app.services.jobs.task_row_queries import active_task_count
from app.services.live import assembly_queries

logger = logging.getLogger(__name__)

#: ``live.assemble_archive`` (``tasks/live/live_assembly.py``), sent by name: the services layer
#: does not import ``app.tasks`` (import-linter's layer contract). Its route is in
#: ``core/celery_routing.py``.
ASSEMBLE_TASK = "live.assemble_archive"


def restart_if_left_pending(db: Session, file: MediaFile) -> bool:
    """Start the work a just-released or just-restored ``file`` was held back from.

    Its live assembly, or a retry of a file left PENDING with no run queued.

    Returns:
        True when an assembly was queued or a retry dispatched.
    """
    if is_unavailable(file):
        return False
    pending = assembly_queries.pending_assemblies(db, [file.uuid])
    if pending:
        end_read_transaction(db)
        from app.core.celery import celery_app

        for assembly in pending:
            celery_app.send_task(ASSEMBLE_TASK, args=[str(assembly.session_uuid)])
        logger.info(f"File {file.id} available again: queued {len(pending)} held-back assembly")
        return True
    if file.status != FileStatus.PENDING:
        return False
    file_id = int(file.id)
    if active_task_count(db, file_id):
        return False
    # The dispatch opens sessions of its own; give this one's connection back first.
    end_read_transaction(db)
    from app.services.jobs.task_recovery_service import task_recovery_service

    started = task_recovery_service.schedule_file_retry(file_id)
    logger.info(f"File {file_id} available again, PENDING with no run queued; restart: {started}")
    return started


#: ``transcription.restart_released_content`` (``tasks/transcription/enrich.py``), sent by name
#: for the same layer reason as :data:`ASSEMBLE_TASK`.
RELEASED_CONTENT_TASK = "transcription.restart_released_content"


def restart_released_content(file: MediaFile) -> bool:
    """Queue the content work a takedown stood down on a just-released COMPLETED file (D-046).

    The per-file content tasks skip a quarantined file (``tasks/holds/hold_skip``); the
    post-transcription sweep re-runs the AI steps on its own, and this queues the rest
    (redaction and speaker attribute detection, where no result exists). A file
    still unavailable, or not COMPLETED (its retry or assembly runs the whole fan-out), is left
    alone.

    Returns:
        True when the work was queued.
    """
    if is_unavailable(file) or file.status != FileStatus.COMPLETED:
        return False
    from app.core.celery import celery_app
    from app.core.media_origin import has_media

    celery_app.send_task(
        RELEASED_CONTENT_TASK,
        args=[int(file.id), str(file.uuid), int(file.user_id)],
        kwargs={"media": has_media(file.source_kind)},
    )
    logger.info(f"File {file.id} released: queued its held-back content work")
    return True
