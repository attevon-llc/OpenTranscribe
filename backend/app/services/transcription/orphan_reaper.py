"""The orphan reaper: requeue, discard or fail transcription stages a dead worker took.

The broker plumbing (reading kombu's ``unacked`` set and the queue lists, restoring or
discarding one delivery, asking live workers what they hold) is ``app.core.broker_orphans``;
this module decides what to do with each orphan, which needs the transcription retry policy
(``transcription_retry``). Beat task ``system.reclaim_orphaned_deliveries``
(``tasks/jobs/recovery.py``) runs :func:`reclaim_orphaned_deliveries`.

The broker helpers are called through the ``broker_orphans`` module object, so a test that
patches one of them there reaches this sweep.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from app.core import broker_orphans
from app.core import task_liveness
from app.core import task_replay
from app.core.broker_orphans import UnackedDelivery
from app.core.task_config import task_recovery_config
from app.services.transcription import transcription_retry

logger = logging.getLogger(__name__)


def _requeue_or_fail(delivery: UnackedDelivery, client: Any, connection: Any) -> str:
    """Act on one orphan. Returns the summary key for what happened."""
    run_id = delivery.run_id or ""
    status = transcription_retry.run_status(run_id)
    if status == "unknown":
        return "skipped"
    if status in ("finished", "cancelled"):
        # A late copy of a run that already ended (or was replaced), or of a file the user is
        # cancelling: never redeliver it. ``reconcile_cancellation`` resolves the latter.
        broker_orphans.discard_delivery(client, delivery.tag)
        return "discarded"
    if status == "parked":
        # The file is under takedown: no automatic path runs it again (D-046). Retire the run;
        # its release restarts the file (``takedown.release_restart``).
        if transcription_retry.park_quarantined_run(run_id) is None:
            # Released meanwhile: the run is current again, so the next pass requeues it.
            return "skipped"
        broker_orphans.discard_delivery(client, delivery.tag)
        return "parked"
    if status == "trashed":
        # The file is in the trash: never redelivered into it. The run is left as it is, and
        # the health check recovers it as lost once the file is restored.
        broker_orphans.discard_delivery(client, delivery.tag)
        return "trashed"
    allowed, count = transcription_retry.allow_infra_requeue(delivery.file_uuid or run_id)
    if not allowed:
        broker_orphans.discard_delivery(client, delivery.tag)
        transcription_retry.fail_interrupted_run(run_id)
        return "exhausted"
    # Queued BEFORE the restore, so no window exists in which the health check reads the run
    # as neither running nor queued and re-dispatches it beside the restored message.
    task_liveness.mark_queued(run_id)
    if not broker_orphans.restore_to_front(delivery.tag, connection=connection):
        return "skipped"
    logger.warning(
        "Requeued %s of run %s (file %s) at the front of %s: its worker is gone "
        "(infrastructure requeue %d of %d)",
        delivery.task_name,
        run_id,
        delivery.file_uuid,
        delivery.queue,
        count,
        task_recovery_config.TRANSCRIPTION_MAX_INFRA_REQUEUES,
    )
    return "requeued"


UNTRACKED_REQUEUES_KEY = "broker_orphan_requeues:{task_id}"


def _count_untracked_requeue(client: Any, task_id: str) -> int:
    key = UNTRACKED_REQUEUES_KEY.format(task_id=task_id)
    pipe = client.pipeline()
    pipe.incr(key)
    pipe.expire(key, 86400)
    return int(pipe.execute()[0])


def _reclaim_untracked(delivery: UnackedDelivery, client: Any, connection: Any) -> str | None:
    """Act on one untracked delivery no live worker holds. None when it is not an orphan."""
    task_id = delivery.stage_id or ""
    alive = task_replay.is_alive(task_id)
    if alive is None:
        return "skipped"
    if alive:
        return None  # heartbeating: a live worker runs it, whatever inspect said
    if task_id in task_replay.replay_tracked_ids([task_id]):
        # task_replay re-sends it under this id; restoring this copy too would run it twice.
        broker_orphans.discard_delivery(client, delivery.tag)
        return "discarded"
    count = _count_untracked_requeue(client, task_id)
    if count > task_recovery_config.BROKER_ORPHAN_MAX_REQUEUES:
        broker_orphans.discard_delivery(client, delivery.tag)
        logger.error(
            "Dropped %s (%s) from %s: its worker was lost %d times",
            delivery.task_name,
            task_id,
            delivery.queue,
            count - 1,
        )
        return "exhausted"
    if not broker_orphans.restore_to_front(delivery.tag, connection=connection):
        return "skipped"
    logger.warning(
        "Requeued %s (%s) at the front of %s: no live worker holds it (requeue %d of %d)",
        delivery.task_name,
        task_id,
        delivery.queue,
        count,
        task_recovery_config.BROKER_ORPHAN_MAX_REQUEUES,
    )
    return "requeued"


def reclaim_orphaned_deliveries(
    connection: Any = None,
    held_ids: set[str] | None = None,
    now: float | None = None,
) -> dict[str, int]:
    """Requeue (or, past the cap, fail) every orphaned delivery. Counts by outcome.

    Args:
        connection: A kombu connection to the broker; defaults to the app's.
        held_ids: Celery ids live workers hold; defaults to asking them
            (:func:`app.core.broker_orphans.held_by_live_workers`). Injectable for tests.
        now: Clock override for tests.
    """
    summary = {
        "unacked": 0,
        "orphaned": 0,
        "requeued": 0,
        "discarded": 0,
        "parked": 0,
        "trashed": 0,
        "exhausted": 0,
        "skipped": 0,
        "lost_runs": 0,
    }
    owns_connection = connection is None
    conn = broker_orphans.broker_connection() if owns_connection else connection
    try:
        client = conn.default_channel.client
        # Lists BEFORE unacked, and both again before the lost-run pass: a message moves
        # list -> unacked when a worker takes it and unacked -> list when a cold shutdown
        # restores it, and either move between two single reads would hide it from both.
        queued_early = broker_orphans.read_queued_run_ids(client)
        deliveries = broker_orphans.read_unacked(client)
        summary["unacked"] = len(deliveries)
        _held, orphaned = broker_orphans.classify(deliveries, now=now)
        clock = time.time() if now is None else now
        untracked = [
            d
            for d in deliveries
            if broker_orphans.is_untracked_candidate(
                d, clock, task_recovery_config.BROKER_ORPHAN_UNTRACKED_STALE
            )
        ]
        if orphaned or untracked:
            live = broker_orphans.held_by_live_workers() if held_ids is None else held_ids
            if live is None:
                summary["error"] = 1
                return summary
            for delivery in orphaned:
                if delivery.stage_id in live:
                    continue
                summary["orphaned"] += 1
                summary[_requeue_or_fail(delivery, client, conn)] += 1
            for delivery in untracked:
                if delivery.stage_id in live:
                    continue
                outcome = _reclaim_untracked(delivery, client, conn)
                if outcome is not None:
                    summary["orphaned"] += 1
                    summary[outcome] += 1
        # Runs whose worker AND message are gone: nothing to put back, so re-dispatch.
        # A run whose stage message waits on a queue list (a cold shutdown puts the running
        # stage back at the head) is not lost either: it is first in line, not gone.
        queued_late = broker_orphans.read_queued_run_ids(client)
        if queued_early is None or queued_late is None:
            # The lists were too large to read, so a run waiting there cannot be ruled out:
            # judge none lost this sweep rather than re-dispatch one that is first in line.
            summary["queues_unread"] = 1
            return summary
        in_broker = (
            {d.run_id for d in deliveries if d.run_id}
            | {d.run_id for d in broker_orphans.read_unacked(client) if d.run_id}
            | queued_early
            | queued_late
        )
        summary["lost_runs"] = transcription_retry.recover_lost_runs(exclude=in_broker)
        return summary
    except broker_orphans.BROKER_ERRORS as e:  # conclude nothing from an unreadable broker
        logger.warning("Orphaned-delivery sweep skipped: %s", e, exc_info=True)
        summary["error"] = 1
        return summary
    finally:
        if owns_connection:
            conn.release()
