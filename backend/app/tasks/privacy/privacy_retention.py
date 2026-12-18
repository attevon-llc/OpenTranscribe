"""One daily sweep for the privacy rights tables and profiles (issue #1132).

Profile expiry, consent-record retention, export archives and the request log, in that order,
each bounded per run (``services/privacy/retention_steps.py`` has the rules). Every setting is
off by default, so a deployment that configured nothing sees a handful of indexed reads.

The existing ``privacy.voiceprint_retention_sweep`` (per-file voiceprints) is a separate task and
unchanged. The OpenSearch audit indices are pruned by ``audit.retention_sweep``.
"""

from __future__ import annotations

import logging
from datetime import UTC
from datetime import datetime
from typing import Any

from app.core.celery import celery_app
from app.core.queues import UtilityPriority
from app.core.task_policy import OneShotTask
from app.db.base import SessionLocal
from app.services.privacy import retention_steps

logger = logging.getLogger(__name__)

TASK_NAME = "privacy.retention_sweep"


@celery_app.task(
    name=TASK_NAME,
    base=OneShotTask,
    priority=UtilityPriority.BACKGROUND,
    soft_time_limit=900,
    time_limit=960,
)
def privacy_retention_sweep() -> dict[str, Any]:
    """Run the four retention steps once. Returns the per-step counts."""
    results = retention_steps.run_sweep(SessionLocal, datetime.now(UTC))
    if any(r.get("expired") or r.get("deleted") or r.get("failed_stale") for r in results.values()):
        logger.info("privacy retention sweep: %s", results)
    return results
