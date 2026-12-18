"""Transcription-recovery alert gauges, refreshed on the full ``/metrics`` page.

Split from ``core.celery_metrics`` because they read Postgres: the queue gauges there are
broker-only, and ``app.core`` does not import the services layer.
"""

from __future__ import annotations

import logging

import redis
from kombu.exceptions import KombuError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.env import env_int
from app.core.metrics import transcription_files_infra_requeued
from app.core.metrics import transcription_runs_without_lease
from app.services.jobs import file_job_queries
from app.services.jobs import task_row_queries

logger = logging.getLogger(__name__)

# Broker, database, or a stored value that no longer parses; anything else is a bug.
_SCRAPE_ERRORS = (KombuError, redis.RedisError, SQLAlchemyError, OSError, ValueError, TypeError)


def _count_in_flight(db: Session, file_uuids: list[str]) -> int:
    """How many of ``file_uuids`` are not in a terminal status (issue #1162).

    The requeue counter is cleared when a file's status becomes terminal; this is the second
    line of defence, for entries written before that clear existed or by a path it missed.
    A uuid with no file row (deleted since) is not in flight either.
    """
    if not file_uuids:
        return 0
    from app.core.infra_requeue_reset import TERMINAL_FILE_STATUSES

    return file_job_queries.count_files_not_in_statuses(db, file_uuids, TERMINAL_FILE_STATUSES)


def update_transcription_lease_metrics(db: Session) -> None:
    """Refresh the two transcription-recovery alert gauges (full ``/metrics`` page only).

    ``db`` is the scrape request's session.

    ``transcription_runs_without_lease``: non-terminal transcription runs that are neither
    running nor queued -- what recovery exists to fix, so it should read 0.
    ``transcription_files_infra_requeued``: files at or past the poison-alert threshold.
    One indexed query and one MGET; any failure leaves the gauges untouched.
    """
    try:
        from app.core.task_liveness import TRANSCRIPTION_TASK_TYPE
        from app.core.task_liveness import RunState
        from app.core.task_liveness import files_requeued_at_least
        from app.core.task_liveness import probe_runs

        run_ids = task_row_queries.active_run_ids(db, TRANSCRIPTION_TASK_TYPE)
        runs = probe_runs(run_ids)
        if all(run.state != RunState.UNKNOWN for run in runs.values()):
            dead = sum(1 for run in runs.values() if run.state == RunState.DEAD)
            transcription_runs_without_lease.set(dead)
        threshold = env_int("TRANSCRIPTION_INFRA_REQUEUE_ALERT_THRESHOLD", 3, minimum=1, clamp=True)
        requeued = files_requeued_at_least(threshold)
        if requeued is not None:
            transcription_files_infra_requeued.set(_count_in_flight(db, requeued))
    except _SCRAPE_ERRORS as exc:  # scrape must never fail on a backing store
        db.rollback()  # the next projection shares this session
        logger.warning("Transcription lease metrics skipped: %s", exc, exc_info=True)
