"""The live sweeps (issue #69): stale sessions, and live archives nothing stands behind.

``live.sweep_sessions`` closes live sessions whose engine or browser went away;
``live.sweep_orphan_archives`` removes ``live/`` and ``live-parts/`` archives no session or file
stands behind; ``live.redispatch_assembly`` queues the assembly again for a session whose
recording was never written.
The scheduling shells of ``services/live/sweeper.py``, ``services/live/archive_orphans.py`` and
``services/live/assembly_redispatch.py`` (what is swept and why lives there). The session sweep runs
from Celery beat every 60 s on the utility queue; the beat entry carries ``expires`` so a tick that
queued behind a stall is dropped instead of piling up (Celery docs, periodic tasks). Every tick is
bounded by the sweeper's batch size and is safe to repeat: a session is claimed by one atomic
statement, so overlapping ticks never end the same session twice.
"""

from __future__ import annotations

import logging
from datetime import UTC
from datetime import datetime
from typing import TYPE_CHECKING
from typing import Any

from app.core import constants
from app.core.celery import celery_app
from app.core.queues import UtilityPriority
from app.db.session_utils import session_scope
from app.services.live import archive_orphans
from app.services.live import assembly_redispatch
from app.services.live import sweeper
from app.services.system_settings_service import get_setting_int
from app.tasks.live_handoff import PORTS

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


def _discard_file(db: Session, file_id: int) -> bool:
    """Remove a session's file through the one canonical destroy; ``True`` when it is gone."""
    from app.models.media import MediaFile
    from app.services.file_cleanup_service import purge_media_file

    media = db.get(MediaFile, file_id)
    if media is None:
        return True
    return bool(purge_media_file(db, media).get("deleted"))


@celery_app.task(name="live.sweep_sessions", priority=UtilityPriority.OPERATIONAL)
def sweep_live_sessions() -> dict[str, Any]:
    """Close the stale live sessions, a bounded batch per kind."""
    with session_scope() as db:
        abandon_after_s = get_setting_int(
            db, constants.LIVE_ABANDON_AFTER_S_KEY, constants.DEFAULT_LIVE_ABANDON_AFTER_S
        )
    report = sweeper.sweep(
        session_scope,
        PORTS,
        _discard_file,
        now=datetime.now(UTC),
        abandon_after_s=abandon_after_s,
    )
    if report.failed:
        logger.warning("Live sweep: %d session(s) failed and will be retried", report.failed)
    return {
        "discarded": report.discarded,
        "abandoned": report.abandoned,
        "failed": report.failed,
    }


@celery_app.task(name="live.sweep_orphan_archives", priority=UtilityPriority.OPERATIONAL)
def sweep_orphan_live_archives() -> dict[str, Any]:
    """Discard the live archives (``live/``, ``live-parts/``) of revoked, erased or recovered sessions.

    A revoked or erased session must never reappear: an engine that completed its upload late,
    or died before aborting it, leaves an object no row points at. Beat runs this every 15
    minutes with ``expires`` (Celery docs, periodic tasks); a storage outage raises and the next
    tick retries.
    """
    report = archive_orphans.sweep(session_scope)
    return {"examined": report.examined, "removed": report.removed, "refused": report.refused}


@celery_app.task(name="live.redispatch_assembly", priority=UtilityPriority.OPERATIONAL)
def redispatch_live_assembly() -> dict[str, Any]:
    """Queue ``live.assemble_archive`` again for sessions whose parts still wait for it.

    A lost message or an exhausted retry budget must not leave a recording unassembled until
    the parts expire. Beat runs this every 10 minutes with ``expires``; the assembly is
    idempotent, so a repeat is harmless, and a storage outage raises and the next tick retries.
    """
    report = assembly_redispatch.sweep(session_scope, PORTS.assemble, now=datetime.now(UTC))
    if report.failed:
        logger.warning("Live assembly re-dispatch: %d session(s) failed", report.failed)
    return {"examined": report.examined, "queued": report.queued, "failed": report.failed}
