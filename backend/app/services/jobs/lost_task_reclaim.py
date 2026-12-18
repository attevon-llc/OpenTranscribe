"""The lost-task sweep (issue #1067): re-send the runs whose worker died, mark their rows.

The records, heartbeats and ``REPLAYABLE_TASKS`` are in ``app.core.task_replay`` (Redis only);
this is the half that also reads and writes the ``task`` row, so it lives with the job services.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from typing import Any

import redis

from app.core import redis as redis_core
from app.core.task_config import task_recovery_config
from app.core.task_replay import CLAIM_KEY
from app.core.task_replay import HEARTBEAT_KEY
from app.core.task_replay import REPLAY_HASH
from app.core.task_replay import decode_field
from app.core.task_replay import is_replayable
from app.db.session_utils import session_scope
from app.services.jobs import task_row_queries
from app.services.jobs.task_status import update_task_status

logger = logging.getLogger(__name__)


def _mark_task_row(task_id: str, status: str, message: str | None) -> None:
    """Move a non-terminal Task row (if the task keeps one under this id) to ``status``."""
    from app.db.session_utils import session_scope

    with session_scope() as db:
        row = task_row_queries.get_task(db, task_id)
        if row is None or row.status not in ("pending", "in_progress"):
            return
        update_task_status(
            db,
            task_id,
            status,
            error_message=message,
            completed=status == "failed",
        )


def _task_row_is_terminal(task_id: str) -> bool:
    with session_scope() as db:
        status = task_row_queries.task_status_of(db, task_id)
        return status is not None and status not in ("pending", "in_progress")


def reclaim_lost_tasks(send_task: Callable[..., Any] | None = None) -> dict[str, int]:
    """Re-send every recorded run whose heartbeat has lapsed. Returns counts by outcome.

    ``send_task`` defaults to ``celery_app.send_task`` and is injectable for tests.
    """
    summary = {"records": 0, "alive": 0, "replayed": 0, "exhausted": 0, "dropped": 0}
    try:
        client = redis_core.get_request_redis()
        records = client.hgetall(REPLAY_HASH)
    except (redis.RedisError, OSError) as e:  # conclude nothing from an unreadable Redis
        logger.warning("Lost-task sweep skipped, Redis unreadable: %s", e, exc_info=True)
        summary["error"] = 1
        return summary
    if not records:
        return summary

    if send_task is None:
        from app.core.celery import celery_app

        send_task = celery_app.send_task

    decoded = {decode_field(k): decode_field(v) for k, v in records.items()}
    ids = [t for t in decoded if t]
    summary["records"] = len(ids)
    try:
        beats = client.mget([HEARTBEAT_KEY.format(task_id=t) for t in ids])
    except (redis.RedisError, OSError) as e:
        logger.warning("Lost-task sweep skipped, heartbeats unreadable: %s", e, exc_info=True)
        summary["error"] = 1
        return summary

    config = task_recovery_config
    now = time.time()
    for task_id, beat in zip(ids, beats, strict=True):
        if beat is not None:
            summary["alive"] += 1
            continue
        try:
            record = json.loads(decoded[task_id] or "{}")
        except ValueError:
            record = {}
        recorded_at = float(record.get("recorded_at") or 0)
        if now - recorded_at < config.TASK_HEARTBEAT_TTL:
            # Recorded and beaten in one pipeline, so this is only a clock-skew guard.
            summary["alive"] += 1
            continue
        # One sweep acts on a given run at a time.
        if not client.set(
            CLAIM_KEY.format(task_id=task_id), "1", nx=True, ex=config.TASK_HEARTBEAT_TTL
        ):
            continue

        name = record.get("name")
        attempt = int(record.get("attempt") or 0)
        too_old = now - recorded_at > config.TASK_REPLAY_MAX_AGE
        if not is_replayable(name) or too_old or _task_row_is_terminal(task_id):
            client.hdel(REPLAY_HASH, task_id)
            summary["dropped"] += 1
            continue
        if attempt >= config.TASK_REPLAY_MAX_ATTEMPTS:
            client.hdel(REPLAY_HASH, task_id)
            logger.error(
                "%s[%s] lost its worker %d time(s); not replaying it again",
                name,
                task_id,
                attempt + 1,
            )
            _mark_task_row(
                task_id,
                "failed",
                f"Worker lost {attempt + 1} time(s) while running this task (e.g. out of memory)",
            )
            summary["exhausted"] += 1
            continue

        record["attempt"] = attempt + 1
        client.hset(REPLAY_HASH, task_id, json.dumps(record))
        options: dict[str, Any] = {"task_id": task_id}
        if record.get("queue"):
            options["queue"] = record["queue"]
        if record.get("priority") is not None:
            options["priority"] = record["priority"]
        send_task(name, args=record.get("args") or [], kwargs=record.get("kwargs") or {}, **options)
        _mark_task_row(task_id, "pending", None)
        logger.warning(
            "Replayed %s[%s] after its worker was lost (replay %d of %d)",
            name,
            task_id,
            attempt + 1,
            config.TASK_REPLAY_MAX_ATTEMPTS,
        )
        summary["replayed"] += 1
    return summary
