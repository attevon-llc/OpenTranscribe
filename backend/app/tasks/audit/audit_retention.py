"""Retention for the prunable Postgres audit tables (migration v453).

``AUDIT_LOG_RETENTION_DAYS`` is ``0`` (keep forever) by default and never below
``AUDIT_RETENTION_FLOOR_DAYS``. The sweep calls the ``audit_prune`` SQL function, which is the
only way the application role can delete an audit row: it refuses any table outside its
hardcoded list (``auth_config_audit``, ``support_access_use``) and clamps the age to the floor
itself, so a wrong value here cannot delete a younger row. The erasure ledger, the takedown
tables and the support-access grants are evidence and are never pruned; ``legal_acceptance``
keeps its own sweep (``tasks/legal_retention.py``).

The OpenSearch audit indices ``audit-logs-YYYY.MM`` follow the same value
(``services/audit_index_retention``): a month's index goes once the month ended more than
``AUDIT_LOG_RETENTION_DAYS`` ago, by its exact name, never by pattern.
"""

import logging
from typing import Any

from opensearchpy.exceptions import OpenSearchException
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.celery import celery_app
from app.core.config import settings
from app.core.constants.audit import AUDIT_RETENTION_FLOOR_DAYS
from app.core.queues import UtilityPriority
from app.core.task_policy import OneShotTask
from app.db.audit_protection import prunable_tables
from app.services.audit.audit_index_retention import IndexPruneResult
from app.services.audit.audit_index_retention import build_client
from app.services.audit.audit_index_retention import prune_audit_indices

logger = logging.getLogger(__name__)

TASK_NAME = "audit.retention_sweep"


def prune_audit_tables(db: Session, keep_days: int) -> dict[str, int]:
    """Prune every prunable table older than ``keep_days`` in the caller's transaction.

    Returns the number of rows removed per table. ``keep_days`` below the floor is clamped by
    the SQL function, not trusted here.
    """
    removed: dict[str, int] = {}
    for table in prunable_tables():
        removed[table.name] = int(
            db.execute(
                text("SELECT audit_prune(CAST(:t AS regclass), :d)"),
                {"t": f"public.{table.name}", "d": int(keep_days)},
            ).scalar()
            or 0
        )
    return removed


@celery_app.task(bind=True, name=TASK_NAME, base=OneShotTask, priority=UtilityPriority.BACKGROUND)
def audit_retention_sweep(self: Any) -> dict:  # bind=True signature
    """Delete audit rows older than ``AUDIT_LOG_RETENTION_DAYS`` (no-op when it is 0)."""
    from app.auth.audit import audit_logger
    from app.auth.audit_events import AuditEventType
    from app.auth.audit_events import AuditOutcome
    from app.db.session_utils import session_scope

    days = settings.AUDIT_LOG_RETENTION_DAYS
    if days <= 0:
        return {"status": "disabled", "removed": {}, "indices": {"deleted": [], "failed": []}}
    days = max(days, AUDIT_RETENTION_FLOOR_DAYS)
    with session_scope() as db:
        removed = prune_audit_tables(db, days)
    indices = IndexPruneResult()
    if settings.AUDIT_LOG_TO_OPENSEARCH:
        try:
            indices = prune_audit_indices(build_client(), days)
        except (OpenSearchException, OSError, ValueError, RuntimeError) as exc:
            # The Postgres half above must not depend on the cluster (RuntimeError: sigv4 with no
            # credentials; ValueError: a malformed endpoint).
            logger.warning("Audit index retention skipped (%s)", type(exc).__name__)
            indices.error = type(exc).__name__
    total = sum(removed.values())
    if total or indices.deleted:
        logger.info(
            "Audit retention: removed %d row(s) and %d index(es) older than %d days",
            total,
            len(indices.deleted),
            days,
        )
        audit_logger.log(
            event_type=AuditEventType.AUDIT_RECORDS_PRUNED,
            outcome=AuditOutcome.SUCCESS,
            details={
                "retention_days": days,
                "rows_by_table": removed,
                "indices_deleted": indices.deleted,
            },
        )
    return {
        "status": "ok",
        "removed": removed,
        "indices": {"deleted": indices.deleted, "failed": indices.failed, "error": indices.error},
    }
