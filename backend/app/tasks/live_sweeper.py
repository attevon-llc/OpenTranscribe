"""``live.sweep_sessions``: close live sessions whose engine or browser went away (issue #69).

The scheduling shell of ``services/live/sweeper.py`` (what is swept and why lives there). It runs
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
