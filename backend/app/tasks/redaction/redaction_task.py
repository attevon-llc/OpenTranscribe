"""Celery task: content-redaction detection (dedicated CPU service).

**Dispatch is gated, not unconditional.** Redaction is opt-out by default
(``DEFAULT_REDACTION_ENABLED = False``) because the scan delays transcript display,
so the pipeline only dispatches this task when the owner has redaction enabled or an
admin forces it — see ``tasks/transcription/enrich.py::_dispatch_redaction``,
which returns early unless ``resolve_effective_config(db, user_id).enabled``. A user
who enables redaction later gets detection dispatched **lazily, the first time they
open the file**, so an existing transcript with no spans is expected rather than a bug.

Once it does run, it runs **once per transcript**: detection spans are cached on the
segments, and enabling/disabling, categories, and style are all applied at read time,
so this never reruns when settings change. Only segment text edits or an admin model
upgrade re-trigger detection.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING
from typing import Any

import redis
from celery.signals import worker_ready
from redis.lock import Lock
from sqlalchemy.exc import SQLAlchemyError

from app.core.celery import celery_app
from app.core.config import settings
from app.core.constants.notifications import NOTIFICATION_TYPE_REDACTION_STATUS
from app.core.enums import PostProcessingTask
from app.core.env import env_bool
from app.core.queues import RedactionPriority
from app.core.redaction_defaults import REDACTION_MODEL_VERSION
from app.core.redaction_defaults import REDACTION_STATUS_DONE
from app.core.redis import get_request_redis
from app.core.task_policy import OneShotTask
from app.core.task_policy import TransientTask
from app.services.engine_roles.backoff import DEFAULT_POLICY
from app.services.engine_roles.waiting import WaitingState
from app.services.engine_roles.waiting import mark_waiting
from app.services.engine_roles.waiting import waiting_message
from app.services.files.post_processing_status import tracks_post_processing
from app.services.redaction.engine_waiting import RedactionEngineWaitingError
from app.utils import benchmark_timing
from app.utils.redis_lease import LeaseHeartbeat
from app.utils.redis_lease import adopt_lease_lock
from app.utils.redis_lease import make_lease_lock
from app.utils.task_utils import task_error_text

if TYPE_CHECKING:
    from app.models.media import MediaFile

logger = logging.getLogger(__name__)

#: One admin reindex run at a time: a second run would queue a second detector scan of every
#: file, each able to bill the owner's LLM detector. The trigger claims this lease and hands
#: its token to the task, which renews it while it dispatches and then releases it. A lease
#: (``app/utils/redis_lease.py``), like ``task_lock``, and it fails closed the same way: no
#: Redis, no run (the broker is the same Redis, so nothing could be queued anyway).
REINDEX_LEASE_KEY = "redaction_reindex_all"
#: How long a claim waits for its task to start. Nothing renews it before the task runs and the
#: redaction queue can be busy with scans; a claim whose task never runs lapses after this.
REINDEX_CLAIM_TTL_S = 3600
#: The lease TTL once the task holds it and renews it.
REINDEX_LEASE_TTL_S = 60
#: Longest the task renews the lease (dispatching is one publish per file).
REINDEX_MAX_HOLD_S = 1800


def _mark_redaction_task(
    task_id: str,
    status: str,
    *,
    progress: float | None = None,
    error_message: str | None = None,
) -> None:
    """Record a status/progress transition, in its own short session.

    Best-effort and must never mask the caller's real outcome — a bookkeeping
    failure here logs and is swallowed, matching every other best-effort side
    path in this module (the WebSocket notification below).
    """
    from app.db.session_utils import session_scope
    from app.services.jobs.task_status import update_task_status

    try:
        with session_scope() as db:
            update_task_status(
                db,
                task_id,
                status,
                progress=progress,
                error_message=error_message,
                completed=status in ("completed", "failed", "skipped"),
            )
    except SQLAlchemyError as exc:
        logger.warning(
            "Could not update redaction task record %s to %s: %s",
            task_id,
            status,
            exc,
            exc_info=True,
        )


def _wait_for_engine(
    task: Any, task_id: str, file_id: int, waiting: RedactionEngineWaitingError
) -> dict[str, Any]:
    """The detector's engine role is not serving: bounded retries, then park as waiting.

    The scan left the file ``pending``, which ``llm_guard`` defers on. Retries follow
    ``engine_roles.backoff.DEFAULT_POLICY``; once spent the task row waits for the role and
    ``system.health_check`` re-sends it (``tasks/engine_role_targets``) when it is ready.
    """
    from app.db.session_utils import session_scope

    unavailable = waiting.unavailable
    attempt = int(task.request.retries)
    if DEFAULT_POLICY.can_retry(attempt):
        countdown = DEFAULT_POLICY.delay(attempt, unavailable.retry_after_s)
        logger.warning(
            "Redaction detection for file %s: engine role %s not serving; retry %d/%d in %ds",
            file_id,
            unavailable.role.value,
            attempt + 1,
            DEFAULT_POLICY.max_retries,
            countdown,
        )
        _mark_redaction_task(
            task_id,
            "pending",
            error_message=waiting_message(WaitingState(unavailable.role, unavailable.reason)),
        )
        raise task.retry(
            exc=waiting, countdown=countdown, max_retries=DEFAULT_POLICY.max_retries
        ) from waiting
    with session_scope() as db:
        state = mark_waiting(db, task_id, unavailable)
    return {"status": "waiting", "file_id": file_id, "waiting_for": state.role.value}


@celery_app.task(
    bind=True,
    name="redaction.detect",
    base=TransientTask,
    priority=RedactionPriority.PIPELINE_AUTO,
    max_retries=2,
    default_retry_delay=30,
)
@tracks_post_processing(PostProcessingTask.REDACTION, file_param="file_id")
def redaction_detect_task(
    self: Any,
    file_id: int,
    user_id: int | None = None,
    pipeline_task_id: str | None = None,
    only_stale: bool = False,
) -> dict[str, Any]:
    """Detect + cache redaction spans for every segment of a file.

    ``only_stale`` is the reindex backfill's request (``redaction.reindex_all``): a file whose
    scan is ``done`` at the current ``REDACTION_MODEL_VERSION`` is skipped. The backfill
    selects stale files when it dispatches, but the version only changes when each detect
    finishes, so a second trigger a minute later queues the same files again; this check is
    what makes that duplicate a no-op instead of a second, LLM-billed scan. Every other
    caller (the pipeline, an edit's re-scan, an explicit re-scan, a forced reindex) leaves it
    unset and always scans: they mark the file ``pending`` or replace its segments first, and
    the version alone says nothing about those.

    Task tracking (issue #622): the row is created only after the file is
    confirmed to exist — ``Task.media_file_id`` is a foreign key, so a row
    can't target a file that isn't there. ``task_id`` is ``self.request.id``,
    which Celery keeps stable across ``self.retry()`` calls (a retry re-runs
    the *same* task id after its countdown, it does not dispatch a new one),
    so ``create_task_record``'s existing ``IntegrityError``-and-reuse path is
    what keeps a retried detection from producing duplicate Task rows —
    matching how ``topic_extraction.py``/``summarization.py`` behave under
    their own ``defer_for_redaction`` retries.
    """
    from app.core.enums import FileStatus
    from app.db.session_utils import session_scope
    from app.legal.processing_gate import check_processing_allowed_for_file
    from app.legal.processing_gate import skipped_result
    from app.services.files.file_route_queries import get_file_by_id
    from app.services.holds.hold_guard import is_frozen
    from app.services.jobs.task_status import create_task_record
    from app.services.jobs.task_status import update_task_status
    from app.services.redaction.service import RedactionService
    from app.services.takedown.takedown_processing_hold import is_under_takedown

    task_id = self.request.id
    logger.info("Redaction detection task %s started for file %s", task_id, file_id)
    total_start = time.time()
    benchmark_timing.mark(pipeline_task_id, "redaction_start")

    try:
        # Phase 0 — resolve the file and create/start the Task row in its OWN
        # transaction, committed before the real (possibly-failing) work starts.
        # Sharing one `session_scope` with `detect_and_store` below would mean a
        # detection failure rolls back the tracking row along with it — the
        # exact invisibility bug issue #622 exists to fix, just relocated onto
        # the failure path instead of closed.
        with session_scope() as db:
            media = get_file_by_id(db, file_id)
            if media is None:
                return {"status": "skipped", "reason": "file_not_found"}
            if is_under_takedown(media):
                # D-046: no detection on a file under takedown; the first open after the
                # release queues it (and the release itself does, for a completed file).
                return {"status": "skipped", "reason": "file_under_takedown"}
            refusal = check_processing_allowed_for_file(db, media)
            if refusal is not None:
                return skipped_result(refusal)
            # A RESCAN of a held file would replace the spans it displays and exports with
            # (legal-hold freeze, plan §3.4); its FIRST scan is allowed, or a file where
            # masking is mandated could never be read again.
            if media.redaction_model_version is not None and is_frozen(db, file_id):
                return {"status": "skipped", "reason": "legal_hold"}
            if only_stale and _scan_is_current(media):
                return {"status": "skipped", "reason": "already_current"}
            owner_id = int(media.user_id)
            effective_user_id = user_id or owner_id

            create_task_record(db, task_id, effective_user_id, file_id, "redaction_detection")
            update_task_status(db, task_id, "in_progress", progress=0.1)

            # Guard: don't run while the file is being reprocessed. Enum
            # comparison — str(FileStatus.X) is "FileStatus.X", so the old
            # string form never matched (issue #272).
            needs_no_segments_skip = (
                media.status in (FileStatus.PROCESSING, FileStatus.CANCELLING)
                and not media.transcript_segments
            )

        if needs_no_segments_skip:
            _mark_redaction_task(task_id, "skipped", progress=1.0)
            return {"status": "skipped", "reason": "no_segments"}

        # Phase 1 — the actual (CPU-bound, locally-modeled) detection work.
        # `RedactionService.detect_and_store` owns its own session lifetime —
        # it writes an intermediate `redaction_status` before scanning — so it
        # still needs a session passed in; that pre-existing shape is not
        # something this task-tracking change restructures.
        with session_scope() as db:
            result = RedactionService.detect_and_store(db, file_id)
        _mark_redaction_task(task_id, "completed", progress=1.0)

        benchmark_timing.mark(pipeline_task_id, "redaction_end")
        benchmark_timing.set_context(
            pipeline_task_id,
            {
                "redaction_detectors": result.get("detectors", ""),
                "pii_entities_found": result.get("pii_entities_found", 0),
            },
        )

        _notify(user_id or owner_id, file_id, result)
        logger.info(
            "Redaction detection done for file %s: %s (%.0f ms)",
            file_id,
            result.get("status"),
            (time.time() - total_start) * 1000,
        )
        return {"file_id": file_id, **result}

    except RedactionEngineWaitingError as waiting:
        return _wait_for_engine(self, task_id, file_id, waiting)
    except Exception as exc:
        benchmark_timing.mark(pipeline_task_id, "redaction_end")
        logger.error("Redaction detection failed for file %s: %s", file_id, exc)
        if self.request.retries < self.max_retries:
            # Same task_id retries after the countdown — leave status as
            # in_progress rather than marking it failed for a run that is
            # about to happen again.
            raise self.retry(exc=exc, countdown=30 * (2**self.request.retries)) from exc
        error_text = task_error_text(exc)
        _mark_redaction_task(task_id, "failed", error_message=error_text)
        return {"status": "failed", "file_id": file_id, "error": error_text}


def _scan_is_current(media: MediaFile) -> bool:
    """True when the file's scan finished (``done``) at the current detector version."""
    return (
        media.redaction_status == REDACTION_STATUS_DONE
        and media.redaction_model_version == REDACTION_MODEL_VERSION
    )


def claim_reindex_run() -> str | None:
    """Claim the reindex lease for a new run: its token, or ``None`` while a run holds it."""
    token = uuid.uuid4().hex
    lock = make_lease_lock(get_request_redis(), REINDEX_LEASE_KEY, REINDEX_CLAIM_TTL_S)
    return token if lock.acquire(blocking=False, token=token) else None


def release_reindex_claim(token: str) -> None:
    """Withdraw a claim whose task could not be queued, so the next trigger is not refused."""
    _release(adopt_lease_lock(get_request_redis(), REINDEX_LEASE_KEY, REINDEX_CLAIM_TTL_S, token))


def _release(lock: Lock) -> None:
    try:
        lock.release()
    except redis.exceptions.LockError:
        logger.warning("The redaction reindex lease was no longer ours at release")


def _take_reindex_lease(lease_id: str | None) -> Lock | None:
    """The run's lease: the trigger's claim, or a fresh one when nothing else holds it."""
    client = get_request_redis()
    if lease_id is not None:
        lock = adopt_lease_lock(client, REINDEX_LEASE_KEY, REINDEX_LEASE_TTL_S, lease_id)
        try:
            lock.reacquire()
            return lock
        except redis.exceptions.LockNotOwnedError:
            logger.info("Redaction reindex claim lapsed while queued; taking the lease afresh")
    lock = make_lease_lock(client, REINDEX_LEASE_KEY, REINDEX_LEASE_TTL_S)
    return lock if lock.acquire(blocking=False) else None


@contextmanager
def _reindex_lease(lease_id: str | None) -> Iterator[bool]:
    """Hold the run's lease for the block; yields False when another run holds it."""
    lock = _take_reindex_lease(lease_id)
    heartbeat = None
    if lock is not None:
        heartbeat = LeaseHeartbeat(
            lock, ttl=REINDEX_LEASE_TTL_S, max_hold=REINDEX_MAX_HOLD_S, name=REINDEX_LEASE_KEY
        ).start()
    try:
        yield lock is not None
    finally:
        if heartbeat is not None and lock is not None:
            heartbeat.stop()
            _release(lock)


@celery_app.task(
    bind=True,
    name="redaction.reindex_all",
    base=OneShotTask,
    priority=RedactionPriority.ADMIN_BACKFILL,
)
def redaction_reindex_all_task(
    self: Any, only_stale: bool = True, limit: int | None = None, lease_id: str | None = None
) -> dict:
    """Backfill/re-index redaction spans across completed files.

    Used on first rollout and after a detector model upgrade. ``only_stale`` skips files
    already detected at the current REDACTION_MODEL_VERSION. Chunked dispatch — each file
    is processed by its own ``redaction.detect`` for isolation/retry. Held files are left out:
    a rescan would change what a held file displays (legal-hold freeze, plan §3.4).

    ``lease_id`` is the trigger's claim (:func:`claim_reindex_run`). A run that finds the
    lease held by another run does nothing, so one run's files are scanned once.
    """
    with _reindex_lease(lease_id) as held:
        if not held:
            logger.info("Redaction reindex already running; this run does nothing")
            return {"status": "already_running", "files": 0}
        return _dispatch_reindex(only_stale, limit)


def _dispatch_reindex(only_stale: bool, limit: int | None) -> dict:
    from app.db.session_utils import session_scope
    from app.services.holds.hold_guard import not_held_pred
    from app.services.redaction.reindex_queries import completed_files_for_reindex

    dispatched = 0
    with session_scope() as db:
        rows = completed_files_for_reindex(
            db,
            only_stale=only_stale,
            model_version=REDACTION_MODEL_VERSION,
            limit=limit,
            unfrozen=not_held_pred(),
        )

    for file_id, owner_id in rows:
        redaction_detect_task.delay(file_id=file_id, user_id=owner_id, only_stale=only_stale)
        dispatched += 1

    logger.info("Redaction reindex dispatched %d files (only_stale=%s)", dispatched, only_stale)
    return {"status": "dispatched", "files": dispatched}


def _notify(user_id: int, file_id: int, result: dict) -> None:
    try:
        from app.services.notifications.notification_service import send_task_notification

        send_task_notification(
            user_id,
            NOTIFICATION_TYPE_REDACTION_STATUS,
            status=result.get("status", ""),
            file_id=file_id,
            extra={
                "redacted_segments": result.get("segments", 0),
                "pii_entities_found": result.get("pii_entities_found", 0),
                "language": result.get("language"),
                # Detectors skipped because the transcript language isn't supported.
                "skipped_detectors": result.get("skipped_detectors", []),
            },
        )
    except Exception as exc:
        logger.warning("Failed to send redaction notification: %s", exc, exc_info=True)


@worker_ready.connect
def probe_redaction_detectors(**kwargs: object) -> None:
    """Ask the engine once, at worker start, whether it serves the redaction detectors.

    Only the dedicated celery-redaction worker sets ``PRELOAD_REDACTION_MODELS=true``, so an
    engine outage is logged at its start, not mid-scan. ⚠️ ``worker_ready`` runs in the
    MainProcess main thread, which also runs celery's event loop: the probe is one bounded
    engine call, and a failure is logged, never raised (every scan fails closed on its own).
    Celery imports this module (an ``include=`` entry) before it sends ``worker_ready``.
    """
    if not env_bool("PRELOAD_REDACTION_MODELS", False):
        return
    try:
        from app.services.redaction.detector_probe import probe_detectors

        probe_detectors(use_gliner=settings.REDACTION_PII_USE_GLINER)
    except Exception as e:  # an operator signal; every scan fails closed on its own
        logger.warning(f"Redaction detector probe failed: {e}", exc_info=True)
