"""Celery shell for the privacy export build (issues #1132, #796).

The work is ``services/privacy/export/runner.run_export``. Utility queue: small database pages,
local CPU and one multipart upload; never the GPU or the transcription queues. ``acks_late`` with
``reject_on_worker_lost`` redelivers a job whose worker died, which is safe because the job is
idempotent (a rerun overwrites the same object key). A storage outage retries with backoff
(Celery docs, "Task.retry_backoff"); the last attempt records ``storage_unavailable`` on the row
instead of raising. The time limits bound a runaway build: the soft one records ``timeout``.
"""

from __future__ import annotations

import logging
from typing import Any

from celery.exceptions import SoftTimeLimitExceeded

from app.core.celery import celery_app
from app.core.exceptions import StorageUnavailableError
from app.core.queues import UtilityPriority
from app.services.privacy.export import runner

logger = logging.getLogger(__name__)

TASK_NAME = "privacy.export_build"
SOFT_TIME_LIMIT_SECONDS = 1800
HARD_TIME_LIMIT_SECONDS = 1860
MAX_RETRIES = 2


@celery_app.task(
    bind=True,
    name=TASK_NAME,
    priority=UtilityPriority.OPERATIONAL,
    acks_late=True,
    reject_on_worker_lost=True,
    soft_time_limit=SOFT_TIME_LIMIT_SECONDS,
    time_limit=HARD_TIME_LIMIT_SECONDS,
    max_retries=MAX_RETRIES,
    autoretry_for=(StorageUnavailableError,),
    retry_backoff=30,
    retry_backoff_max=600,
)
def privacy_export_build_task(self: Any, export_uuid: str) -> dict[str, Any]:
    """Build and store the archive of one ``privacy_export`` row."""
    try:
        return runner.run_export(
            export_uuid, final_attempt=self.request.retries >= self.max_retries
        )
    except SoftTimeLimitExceeded:
        from uuid import UUID

        from app.db.session_utils import session_scope
        from app.services.privacy import export_queries

        with session_scope() as db:
            row = export_queries.get_by_uuid(db, UUID(export_uuid))
            if row is not None:
                export_queries.mark_failed(db, int(row.id), "timeout")
        logger.error("Export %s ran past its time limit", export_uuid)
        return {"status": "failed", "code": "timeout"}
