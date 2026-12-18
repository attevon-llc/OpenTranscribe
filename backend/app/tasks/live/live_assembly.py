"""``live.assemble_archive``: turn a finished live session's segments into its recording.

The scheduling shell of ``services/live/assembly_run.py`` (what is assembled, and why each step
is safe to repeat, lives there). Queued by ``finalise_session`` through ``live_handoff.PORTS``
once a session ends with the segments layout, and by the sweeper for a session whose engine died.
Routing is in ``core/celery_routing.py`` (the utility queue); none is set here.

``acks_late`` so a worker that dies mid-assembly hands the task back (Celery docs, task options:
https://docs.celeryq.dev/en/stable/userguide/tasks.html#Task.acks_late), and a storage outage, or
an engine that cannot encode just now, retries with exponential backoff and jitter
(``autoretry_for`` / ``retry_backoff`` / ``retry_backoff_max`` / ``max_retries``); a final failure leaves the parts for the re-dispatch
sweep to find (a file whose session is over keeps them) and the file as it was. A refusal that no
retry can fix (an overlap, a recording no WAV can hold) is not a retry at all: the file goes to
``ERROR`` and its owner is told (``assembly_run``). The soft time limit bounds a stalled
transfer.
"""

from __future__ import annotations

import logging
from typing import Any

from app.core.celery import celery_app
from app.core.exceptions import StorageUnavailableError
from app.core.queues import UtilityPriority
from app.db.session_utils import session_scope
from app.engine_client.errors import EngineBusyError
from app.engine_client.errors import EngineDeadlineError
from app.engine_client.errors import EngineUnavailableError
from app.engine_client.media import MediaUnavailableError
from app.services.live import assembly_run
from app.services.storage.minio_service import STORAGE_UNAVAILABLE_ERRORS
from app.tasks.live.live_handoff import PORTS
from app.tasks.live.live_handoff import notify_assembly_failed

logger = logging.getLogger(__name__)

MAX_RETRIES = 8
SOFT_TIME_LIMIT_S = 1800
TIME_LIMIT_S = 2100


@celery_app.task(
    name="live.assemble_archive",
    priority=UtilityPriority.OPERATIONAL,
    acks_late=True,
    autoretry_for=(
        *STORAGE_UNAVAILABLE_ERRORS,
        StorageUnavailableError,
        EngineBusyError,
        EngineDeadlineError,
        EngineUnavailableError,
        MediaUnavailableError,
    ),
    retry_backoff=30,
    retry_backoff_max=900,
    retry_jitter=True,
    max_retries=MAX_RETRIES,
    soft_time_limit=SOFT_TIME_LIMIT_S,
    time_limit=TIME_LIMIT_S,
)
def assemble_live_archive(session_uuid: str) -> dict[str, Any]:
    """Assemble one session's archive and start the batch pass; arguments are ids only."""
    outcome = assembly_run.run(session_scope, session_uuid, PORTS.dispatch, notify_assembly_failed)
    return {"outcome": outcome}
