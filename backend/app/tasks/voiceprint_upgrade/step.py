"""The voiceprint upgrade's Celery tasks: the continuation, the review re-embed, the watchdog.

``voiceprint_upgrade.step(run_uuid, lease_id)`` runs ONE unit (one file, or one page) through
``services/voiceprint_upgrade/runner.run_one_step`` and re-enqueues itself with
``apply_async(countdown=...)`` (Celery "Calling Tasks": ``countdown``); no worker ever sleeps.

**Single flight.** The run is guarded by a Redis lease ``voiceprint_upgrade:run:<run_uuid>``
(``utils/redis_lease``). A step dispatched without a
token (boot detection, ``resume``, the watchdog) acquires it with a fresh token, non-blocking, and
stands down if another chain holds it; a continuation carries its chain's token and adopts it,
standing down if the lease was lost. A heartbeat renews it during the unit, and before the next
unit is scheduled its TTL is extended past the countdown, so a long pause cannot lapse it. The
message carries ids only: the run uuid and the lease id (the lease's owner token, a random
nonce that names the chain; it authorises nothing outside this lease).

The upgrade is an admin batch, not a per-file post-processing step: it never reports through
``post_processing_status``.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

import redis
from redis.lock import Lock

from app.core.celery import celery_app
from app.core.queues import UtilityPriority
from app.core.redis import get_redis
from app.core.task_policy import DurableTask
from app.core.task_policy import OneShotTask
from app.db.session_utils import session_scope
from app.services.voiceprint_upgrade import repository as repo
from app.services.voiceprint_upgrade.reembed import reembed_speaker
from app.services.voiceprint_upgrade.runner import ACTIVE_STATES
from app.services.voiceprint_upgrade.runner import run_one_step
from app.utils.redis_lease import LeaseHeartbeat
from app.utils.redis_lease import adopt_lease_lock
from app.utils.redis_lease import make_lease_lock

logger = logging.getLogger(__name__)

LEASE_TTL = 300
#: Longest a single unit may hold the lease (an engine call is bounded far below this).
UNIT_MAX_HOLD = 3600
#: The watchdog re-enqueues a running run whose lease has been absent for this long.
WATCHDOG_ABSENT_S = 2 * LEASE_TTL
_WATCHDOG_KEY = "voiceprint_upgrade:watchdog_seen_absent:{run}"


def lease_key(run_uuid: str) -> str:
    """The Redis key of a run's lease."""
    return f"voiceprint_upgrade:run:{run_uuid}"


def _take_lease(client: redis.Redis, run_uuid: str, token: str | None) -> tuple[Lock, str] | None:
    """The lease for this chain, or ``None`` when another chain owns the run."""
    key = lease_key(run_uuid)
    if token is None:
        token = uuid.uuid4().hex
        lock = make_lease_lock(client, key, LEASE_TTL)
        return (lock, token) if lock.acquire(blocking=False, token=token) else None
    lock = adopt_lease_lock(client, key, LEASE_TTL, token)
    try:
        lock.reacquire()
    except redis.exceptions.LockNotOwnedError:
        return None
    return lock, token


@celery_app.task(bind=True, name="voiceprint_upgrade.step", base=DurableTask, max_retries=0)
def voiceprint_upgrade_step(self: Any, run_uuid: str, lease_id: str | None = None) -> dict:
    """Run one unit of the upgrade and schedule the next."""
    client = get_redis()
    held = _take_lease(client, run_uuid, lease_id)
    if held is None:
        logger.info("Voiceprint upgrade %s: another step holds the run; standing down", run_uuid)
        return {"status": "standing_down"}
    lock, token = held
    heartbeat = LeaseHeartbeat(
        lock, ttl=LEASE_TTL, max_hold=UNIT_MAX_HOLD, name=lease_key(run_uuid)
    ).start()
    try:
        outcome = run_one_step(run_uuid)
    except Exception:
        heartbeat.stop()
        # Leave the lease to lapse: the watchdog re-enqueues the run after it does.
        logger.exception("Voiceprint upgrade %s: step failed", run_uuid)
        raise
    heartbeat.stop()
    if heartbeat.lost:
        return {"status": "lease_lost", "phase": outcome.phase}
    if outcome.countdown is None:
        try:
            lock.release()
        except redis.exceptions.LockError:
            logger.warning("Voiceprint upgrade %s: lease was no longer ours", run_uuid)
        return {"status": "idle", "phase": outcome.phase}
    lock.extend(outcome.countdown + LEASE_TTL, replace_ttl=True)
    voiceprint_upgrade_step.apply_async(args=[run_uuid, token], countdown=outcome.countdown)
    return {"status": "continued", "phase": outcome.phase, "countdown": outcome.countdown}


@celery_app.task(
    name="voiceprint_upgrade.reembed_speaker",
    base=OneShotTask,
)
def voiceprint_upgrade_reembed_speaker(speaker_uuid: str, review_uuid: str) -> dict:
    """Re-embed one speaker for a ``low_quality`` review (interactive priority)."""
    return {"status": reembed_speaker(speaker_uuid, review_uuid).value}


@celery_app.task(
    name="voiceprint_upgrade.watchdog", base=OneShotTask, priority=UtilityPriority.ROUTINE
)
def voiceprint_upgrade_watchdog() -> dict:
    """Re-enqueue one step of a running upgrade whose lease has been gone for 2 × its TTL."""
    with session_scope() as db:
        run = repo.open_run(db)
    if run is None or run.state not in ACTIVE_STATES:
        return {"status": "idle"}
    client = get_redis()
    absent_key = _WATCHDOG_KEY.format(run=run.uuid)
    if client.exists(lease_key(run.uuid)):
        client.delete(absent_key)
        return {"status": "alive"}
    # Remember when the lease was first seen absent; act only once it has stayed absent.
    first_seen = client.set(absent_key, "1", nx=True, ex=WATCHDOG_ABSENT_S * 2)
    if first_seen or client.ttl(absent_key) > WATCHDOG_ABSENT_S:
        return {"status": "watching"}
    client.delete(absent_key)
    voiceprint_upgrade_step.apply_async(args=[run.uuid])
    logger.warning("Voiceprint upgrade %s: lease absent, re-enqueued a step", run.uuid)
    return {"status": "requeued"}
