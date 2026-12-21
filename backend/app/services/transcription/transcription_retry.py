"""The one retry policy for a transcription run that ended without finishing.

Every path that ends a run early comes through here, so the rules below hold no matter how
the run ended:

* A stage caught an exception (``finish_failed_run``, called by the stage failure handlers).
* The worker holding a stage died and the broker still has its message
  (``app/core/broker_orphans.py`` asks :func:`allow_infra_requeue` before putting the
  message back at the front of its queue).
* The worker died and the message is gone too (``recover_lost_run``, the health check's
  fallback).

Two classes of failure, two budgets:

PERMANENT (the input is at fault: corrupt or undecodable media, no audio, no speech, an
unsupported format, removed content). Fails at once with the classified user-facing sentence
and is never retried automatically: running the same input again gives the same answer.

TRANSIENT (the infrastructure is at fault: a worker died, out of memory, a lost connection, a
timeout; and anything unclassified). Requeued within minutes, ahead of newer submissions,
until a budget runs out; only then does the file go to ERROR, with a sentence that says it was
interrupted and retried. There are two budgets because the two causes behave differently:

* ``MediaFile.retry_count`` -- a stage RAISED. Bounded by the admin's retry settings
  (``transcription.max_retries`` / ``transcription.retry_limit_enabled``), with exponential
  backoff and jitter between attempts.
* the infrastructure-requeue counter (``task_liveness.record_infra_requeue``) -- the worker
  VANISHED. Deploys, node loss and SIGKILLs must not spend the file's error budget, but a file
  that kills every worker it reaches (a poison input) must still stop:
  ``TRANSCRIPTION_MAX_INFRA_REQUEUES``.
"""

from __future__ import annotations

import logging
from datetime import UTC
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from app.core.enums import FileStatus
from app.core.enums import TranscriptionStage
from app.core.task_config import task_recovery_config
from app.core.task_liveness import clear_infra_requeues
from app.core.task_liveness import record_infra_requeue
from app.core.task_liveness import supersede_run
from app.db.session_utils import end_read_transaction
from app.db.session_utils import session_scope
from app.models.media import MediaFile
from app.models.task import Task
from app.services.files.file_availability import is_unavailable
from app.services.files.file_route_queries import get_file_by_id
from app.services.files.file_status import update_media_file_status
from app.services.jobs.task_status import settle_task_row
from app.services.jobs.task_status import update_task_status
from app.services.system import system_settings_service
from app.services.takedown.takedown_processing_hold import is_under_takedown
from app.services.takedown.takedown_record_queries import lock_file_row
from app.services.takedown.takedown_service import apply_processing_status
from app.services.transcription.error_categorization_service import ErrorCategorizationService
from app.services.transcription.error_categorization_service import FailureClassification
from app.services.transcription.transcription_task_queries import find_task
from app.services.transcription.transcription_task_queries import find_task_for_update
from app.services.transcription.transcription_task_queries import has_newer_transcription
from app.services.transcription.transcription_task_queries import quiet_active_transcriptions
from app.utils.error_classification import INFRASTRUCTURE_CATEGORIES
from app.utils.error_classification import ErrorCategory
from app.utils.error_classification import is_transient
from app.utils.error_classification import transient_retry_delay
from app.utils.task_utils import TASK_STATUS_FAILED

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

#: What a worker-loss recovery stores on the run's Task row.
WORKER_LOST_MESSAGE = "The worker running this file stopped; it was requeued automatically."
#: What a recovery of a run of a file under takedown stores on the run's Task row.
_PARKED_MESSAGE = "The file was taken down; this run was stopped and will restart on release."


class RunOutcome(StrEnum):
    """What the policy did with a run that ended early."""

    RETRIED = "retried"  # a new run was dispatched at retry priority
    FAILED = "failed"  # the file is in ERROR with its reason
    CANCELLED = "cancelled"  # its cancel was requested: recorded as cancelled (issue #1163)
    PARKED = "parked"  # retired; the file is under takedown and waits for release (D-046)


def _error_budget_allows(db: Session, media_file: MediaFile, category: ErrorCategory) -> bool:
    if not is_transient(category):
        return False
    retry_count = int(media_file.retry_count or 0)
    if category == ErrorCategory.AUTH_OR_RATE_LIMIT and retry_count >= 2:
        return False
    return system_settings_service.should_retry_file(db, retry_count)


def _retire_run(db: Session, task_id: str, file_uuid: str, message: str) -> None:
    """Mark the run's Task row failed WITHOUT re-deriving the file's status from it.

    ``update_task_status`` would run the file-status aggregate, which turns a PROCESSING file
    whose only transcription just failed into ERROR (or into COMPLETED, when an older
    unrelated task of the file completed) -- that aggregate is how worker loss used to strand
    files in ERROR. The caller sets the file's status explicitly instead.
    """
    supersede_run(task_id, file_uuid)
    task = find_task(db, task_id)
    if task is not None and task.status in ("pending", "in_progress"):
        settle_task_row(task, TASK_STATUS_FAILED, error_message=message)
    db.commit()


def release_reservation(
    *,
    file_id: int,
    file_uuid: str,
    user_id: int,
    organization_id: int | None,
    task_id: str,
    label: str = "Failure-path",
) -> None:
    """A run that ended without a transcript still fires the completion hook (success=False).

    ``tasks.transcription.hooks`` is the documented cloud-edition seam (``CLOUD_SEAM_VERSION``):
    the closed edition registers its quota release there, so this edge to ``app.tasks`` is kept
    by design, not moved.
    """
    try:
        from app.tasks.transcription.hooks import CompletionContext
        from app.tasks.transcription.hooks import fire_transcription_complete

        fire_transcription_complete(
            CompletionContext(
                file_id=file_id,
                file_uuid=file_uuid,
                user_id=user_id,
                organization_id=organization_id,
                audio_duration_s=0.0,
                run_id=task_id,
                provider="local",
                success=False,
            )
        )
    except Exception:  # boundary: completion hooks must never fail the run
        logger.exception("%s completion hook raised (contained)", label)


def _release_reservation(media_file: MediaFile, task_id: str) -> None:
    release_reservation(
        file_id=int(media_file.id),
        file_uuid=str(media_file.uuid),
        user_id=int(media_file.user_id),
        organization_id=media_file.organization_id,
        task_id=task_id,
    )


def _fail_file(
    db: Session,
    media_file: MediaFile,
    task_id: str,
    category: ErrorCategory,
    message: str,
    *,
    release: bool = True,
) -> RunOutcome:
    file_id = int(media_file.id)
    user_id = int(media_file.user_id)
    file_uuid = str(media_file.uuid)
    update_task_status(db, task_id, "failed", error_message=message, completed=True)
    update_media_file_status(db, file_id, FileStatus.ERROR)
    media_file.last_error_message = message
    media_file.error_category = category.value
    db.commit()
    supersede_run(task_id, file_uuid)
    clear_infra_requeues(file_uuid)
    if release:
        _release_reservation(media_file, task_id)

    from app.services.notifications.transcription_notifications import send_error_notification

    send_error_notification(user_id, file_id, message)
    return RunOutcome.FAILED


def _dispatch_retry(media_file_id: int, countdown: int | None) -> bool:
    from app.services.jobs.task_recovery_service import task_recovery_service

    return task_recovery_service.schedule_file_retry(media_file_id, countdown=countdown)


def _retry_file(
    db: Session,
    media_file: MediaFile,
    task_id: str,
    category: ErrorCategory,
    *,
    task_message: str,
    countdown: int | None,
    attempt_note: str,
) -> RunOutcome:
    """Retire run ``task_id`` and dispatch a replacement at retry priority.

    A file under takedown is parked instead (:func:`_park_quarantined`): no replacement run.
    """
    if is_under_takedown(media_file):
        parked = _park_quarantined(db, media_file, task_id)
        if parked is not None:
            return parked
    file_id = int(media_file.id)
    file_uuid = str(media_file.uuid)
    _retire_run(db, task_id, file_uuid, task_message)
    media_file.error_category = category.value
    media_file.last_recovery_attempt = datetime.now(UTC)
    update_media_file_status(db, file_id, FileStatus.PENDING)
    _release_reservation(media_file, task_id)
    # The dispatch opens sessions of its own; holding this one's connection across it took the
    # engine worker's two-connection pool and failed every retry.
    end_read_transaction(db, media_file)

    if not _dispatch_retry(file_id, countdown):
        logger.error("Could not dispatch the retry of file %s; failing it", file_id)
        return _fail_file(
            db,
            media_file,
            task_id,
            ErrorCategory.RETRIES_EXHAUSTED,
            ErrorCategorizationService.interrupted_message(),
            release=False,  # released above, before the dispatch was attempted
        )

    logger.warning(
        "Requeued file %s after %s (%s)%s",
        file_id,
        category.value,
        attempt_note,
        f", starting in {countdown}s" if countdown else "",
    )
    try:
        from app.services.notifications.transcription_notifications import (
            send_progress_notification,
        )

        send_progress_notification(
            int(media_file.user_id),
            file_id,
            0.0,
            "Retrying after a temporary problem",
            stage=TranscriptionStage.PREPARE,
        )
    except (
        RedisError,
        OSError,
        SQLAlchemyError,
    ) as e:  # a missed notification must not undo the retry
        logger.debug("Retry notification for file %s failed: %s", file_id, e, exc_info=True)
    return RunOutcome.RETRIED


def _park_quarantined(db: Session, media_file: MediaFile, task_id: str) -> RunOutcome | None:
    """Retire a sweep-recovered run of a file under takedown instead of re-dispatching it.

    The file goes back to PENDING, which ``apply_processing_status`` records in
    ``pre_quarantine_status``: release restores PENDING and starts it
    (``takedown.release_restart``). No automatic retry dispatches work for a quarantined file
    (D-046). ``PARKED`` tells a failing stage that no replacement run owns its temp audio.

    The takedown is re-checked under the file's row lock (the one release takes), held until the
    run and the PENDING status are committed together. None when a release landed first: nothing
    is parked and the run is current again.
    """
    file_id = int(media_file.id)
    db.flush()  # the lock re-reads the row over the session's copy (autoflush is off)
    locked = lock_file_row(db, file_id)
    if not is_under_takedown(locked):
        db.commit()
        return None
    apply_processing_status(locked, FileStatus.PENDING)
    _retire_run(db, task_id, str(locked.uuid), _PARKED_MESSAGE)  # commits, releasing the lock
    _release_reservation(locked, task_id)
    end_read_transaction(db, locked)
    logger.warning(
        "Run %s of file %s retired, not requeued: the file is under takedown", task_id, file_id
    )
    return RunOutcome.PARKED


def finish_failed_run(task_id: str, file_id: int, failure: FailureClassification) -> RunOutcome:
    """Decide the fate of a run whose stage raised: fail it, or requeue the file.

    Args:
        task_id: The run (application task id).
        file_id: Its file.
        failure: ``ErrorCategorizationService.classify_failure`` of the raw exception.

    A run whose cancellation was requested is not failed, whatever it raised (issue #1163): a
    stage torn down mid-read or mid-inference raises its own error before it reaches a
    cancellation checkpoint, and that must neither be retried (the user stopped the file) nor
    reported as a failure. It is recorded as cancelled instead.

    Returns:
        ``RETRIED`` when a replacement run was dispatched (the stage must then leave the file
        and its temp audio to that run), ``FAILED`` when the file is now in ERROR,
        ``CANCELLED`` when the run was being cancelled and is now recorded as cancelled.
    """
    with session_scope() as db:
        media_file = get_file_by_id(db, file_id)
        if media_file is None:
            update_task_status(
                db, task_id, "failed", error_message=failure.user_message, completed=True
            )
            return RunOutcome.FAILED
        if _cancel_requested(media_file, task_id):
            file_uuid, user_id = str(media_file.uuid), int(media_file.user_id)
        else:
            return _finish(db, media_file, task_id, failure.retry_category, failure.user_message)
    # Outside the policy's session: the cancellation path opens its own.
    finish_cancelled_run(task_id, file_id, file_uuid, user_id)
    return RunOutcome.CANCELLED


def finish_cancelled_run(task_id: str, file_id: int, file_uuid: str, user_id: int) -> dict:
    """Record a run that ended while being cancelled as cancelled (never as a failure)."""
    from app.services.transcription.cancelled_run import finalize_cancelled_run

    logger.info(
        "Run %s of file %s raised after its cancellation was requested; recording it as "
        "cancelled, not failed",
        task_id,
        file_id,
    )
    return finalize_cancelled_run(task_id, file_id, file_uuid, user_id)


def run_cancel_requested(task_id: str, file_id: int | None) -> bool:
    """Whether run ``task_id`` was asked to stop (its flag, or its file's cancel state).

    For the failure paths outside this module (``on_pipeline_error``, postprocess) that must
    tell a cancelled run from a failed one. False when the database cannot be read: the caller
    then handles the failure as before.
    """
    try:
        with session_scope() as db:
            media_file = get_file_by_id(db, file_id) if file_id is not None else None
            return _cancel_requested(media_file, task_id)
    except SQLAlchemyError as e:  # see docstring
        logger.warning("Could not read the cancel state of run %s: %s", task_id, e, exc_info=True)
        return False


def _finish(
    db: Session, media_file: MediaFile, task_id: str, category: ErrorCategory, user_message: str
) -> RunOutcome:
    if not is_transient(category):
        return _fail_file(db, media_file, task_id, category, user_message)
    retry_count = int(media_file.retry_count or 0)
    if not _error_budget_allows(db, media_file, category):
        logger.warning(
            "File %s failed with %s after %d automatic retries; not retrying again",
            media_file.id,
            category.value,
            retry_count,
        )
        # An infrastructure cause reads as "interrupted and retried"; an unclassified one keeps
        # its own sentence, which says more than a guess about the cause would.
        message = (
            ErrorCategorizationService.interrupted_message()
            if category in INFRASTRUCTURE_CATEGORIES
            else user_message
        )
        return _fail_file(db, media_file, task_id, ErrorCategory.RETRIES_EXHAUSTED, message)
    media_file.retry_count = retry_count + 1
    return _retry_file(
        db,
        media_file,
        task_id,
        category,
        task_message=user_message,
        countdown=transient_retry_delay(category, retry_count),
        attempt_note=f"error retry {retry_count + 1}",
    )


def recover_overrun_run(db: Session, task: Task) -> RunOutcome | None:
    """A run still heartbeating past its duration budget: a hung stage, treated as transient.

    Spends the error budget (with backoff) rather than the infrastructure one: the worker is
    alive, so this is the run failing, not the run being lost. ``supersede_run`` arms the
    cooperative cancel so the hung stage stands down if it ever reaches a checkpoint.
    """
    media_file = get_file_by_id(db, task.media_file_id) if task.media_file_id is not None else None
    if media_file is None:
        return None
    if is_under_takedown(media_file):
        return _park_quarantined(db, media_file, str(task.id))
    if is_unavailable(media_file):
        # In the trash: left as it is; the next pass after the restore stops it.
        return None
    return _finish(
        db,
        media_file,
        str(task.id),
        ErrorCategory.SYSTEM_ERROR,
        "Processing took longer than allowed and was stopped.",
    )


def _cancel_requested(media_file: MediaFile | None, run_id: str) -> bool:
    """Whether run ``run_id`` was asked to stop and no worker has confirmed it yet.

    The run's Task row stays ``in_progress`` until a worker confirms the stop or
    ``reconcile_cancellation`` resolves it, so the row alone reads such a run as current.
    Scoped to this run: its own cancellation flag, or the file's cancel state while the file
    still points at this run (the same ownership rule ``finish_cancelled`` applies), so an
    earlier cancel never reads onto a later run of the same file.
    """
    from app.core.task_cancellation import cancel_requested

    if cancel_requested(run_id):
        return True
    if media_file is None:
        return False
    cancelling = bool(media_file.cancellation_requested) or media_file.status in (
        FileStatus.CANCELLING,
        FileStatus.CANCELLED,
    )
    active = media_file.active_task_id
    return cancelling and (active is None or str(active) == run_id)


def run_status(run_id: str) -> str:
    """Classify a run as current, finished, cancelled, parked, trashed or unknown.

    ``"current"``, ``"finished"`` (terminal, or replaced by a newer run), ``"cancelled"`` (its file
    is being cancelled), ``"parked"`` (its file is under takedown: :func:`park_quarantined_run`,
    never requeued, D-046), ``"trashed"`` (its file is in the trash: never requeued, the run is
    left for the lost-run recovery after a restore) or ``"unknown"``.

    ``unknown`` covers a missing Task row and an unreadable database alike: the broker reaper
    leaves such a message alone rather than act on a guess. ``cancelled`` must never be run
    again: the user asked it to stop.
    """
    try:
        with session_scope() as db:
            task = find_task(db, run_id)
            if task is None:
                return "unknown"
            if task.status not in ("pending", "in_progress"):
                return "finished"
            media_file = (
                get_file_by_id(db, task.media_file_id) if task.media_file_id is not None else None
            )
            if _cancel_requested(media_file, run_id):
                return "cancelled"
            if (
                task.media_file_id is not None
                and task.created_at is not None
                and has_newer_transcription(db, task.media_file_id, run_id, task.created_at)
            ):
                return "finished"
            if is_under_takedown(media_file):
                return "parked"
            if media_file is not None and is_unavailable(media_file):
                return "trashed"
            return "current"
    except SQLAlchemyError as e:  # see docstring
        logger.warning("Could not read the state of run %s: %s", run_id, e, exc_info=True)
        return "unknown"


def allow_infra_requeue(file_uuid: str) -> tuple[bool, int]:
    """Count one infrastructure requeue of ``file_uuid`` and say whether it is within the cap.

    Returns ``(allowed, count)``. An unreadable Redis allows the requeue: the counter lives in
    the broker's own Redis, so if it cannot be read nothing can be requeued either.
    """
    count = record_infra_requeue(file_uuid)
    if count is None:
        return True, 0
    return count <= task_recovery_config.TRANSCRIPTION_MAX_INFRA_REQUEUES, count


def park_quarantined_run(task_id: str) -> RunOutcome | None:
    """Park a run of a file under takedown, its run left by a dead worker or not started yet.

    Called by the broker reaper and by a stage that starts after the takedown landed
    (``run_ownership.superseded_result``). None when the run or its file is unknown, or the file
    is not (or no longer) quarantined.
    """
    with session_scope() as db:
        task = find_task(db, task_id)
        if task is None or task.media_file_id is None:
            return None
        media_file = get_file_by_id(db, task.media_file_id)
        if not is_under_takedown(media_file):
            return None
        return _park_quarantined(db, media_file, task_id)


def fail_interrupted_run(task_id: str) -> RunOutcome | None:
    """Fail a run whose infrastructure requeues are used up. None if the run is unknown."""
    with session_scope() as db:
        task = find_task(db, task_id)
        if task is None or task.media_file_id is None:
            return None
        media_file = get_file_by_id(db, task.media_file_id)
        if media_file is None:
            return None
        logger.error(
            "File %s lost its worker %d times; failing it instead of requeueing it again",
            media_file.id,
            task_recovery_config.TRANSCRIPTION_MAX_INFRA_REQUEUES,
        )
        return _fail_file(
            db,
            media_file,
            task_id,
            ErrorCategory.RETRIES_EXHAUSTED,
            ErrorCategorizationService.interrupted_message(),
        )


def _reclaim_cutoff() -> datetime:
    """Runs created after this instant are too young to be reclaimed as lost (issue #1178)."""
    from datetime import timedelta

    return datetime.now(UTC) - timedelta(seconds=task_recovery_config.TRANSCRIPTION_RECLAIM_GRACE)


def _within_reclaim_grace(task: Task) -> bool:
    """Whether ``task`` was created too recently to have shown that it is alive.

    Dispatch commits the Task row before it writes the run's queued marker, and a stage writes
    its first lease only once a worker picks it up: in between, a healthy run reads exactly
    like a dead one. A row without ``created_at`` is judged by the other signals alone.
    """
    created_at = task.created_at
    if created_at is None:
        return False
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=UTC)
    return created_at > _reclaim_cutoff()


def recover_lost_run(db: Session, task: Task) -> RunOutcome | None:
    """A run whose worker died and whose broker message is gone: re-dispatch or fail it.

    The health check's fallback for a transcription with no lease and no queued marker. The
    broker-side reaper handles the common case (the message is still in the broker) by putting
    that exact stage back; this covers the rest. Spends the infrastructure-requeue budget, not
    the error budget, and dispatches without backoff: nothing about the file was wrong.

    Returns None when there is nothing to recover: the task has no file, its stage message is
    waiting on a queue (or the broker cannot be read), the run is being
    cancelled, another recovery pass already ended the run (the row is re-read under a
    lock, so the reaper and the health check can never both dispatch a replacement for the
    same run), or the run is still inside its reclaim grace window (issue #1178).
    """
    current = find_task_for_update(db, task.id)
    if current is None or current.status not in ("pending", "in_progress"):
        return None
    if _within_reclaim_grace(current):
        logger.debug(
            "Run %s is younger than the reclaim grace (%ds); not reclaiming it",
            current.id,
            task_recovery_config.TRANSCRIPTION_RECLAIM_GRACE,
        )
        return None
    if task.media_file_id is None:
        return None
    from app.core.broker_orphans import queued_run_ids

    queued = queued_run_ids()
    if queued is None or str(task.id) in queued:
        # A cold shutdown put the stage back at the head of its queue: the run is first in
        # line, not lost, and re-dispatching it would run it twice. An unreadable broker
        # concludes nothing.
        return None
    media_file = get_file_by_id(db, task.media_file_id)
    if media_file is None:
        return None
    if _cancel_requested(media_file, str(task.id)):
        # A replacement run would carry no cancellation flag and transcribe a file the user
        # stopped. The worker is gone, so ``reconcile_cancellation`` resolves it to CANCELLED.
        return None
    from app.core.broker_orphans import discard_run_deliveries

    # Its message may still sit in the broker's unacked set, where it would inflate the
    # reserved metric and be redelivered when the visibility timeout ends.
    discard_run_deliveries(str(task.id))
    if is_under_takedown(media_file):
        return _park_quarantined(db, media_file, str(task.id))
    if is_unavailable(media_file):
        # In the trash (the trash-time cancel is best effort): not re-dispatched. The run stays
        # as it is, and the first pass after the restore recovers it as lost.
        return None
    allowed, count = allow_infra_requeue(str(media_file.uuid))
    if not allowed:
        logger.error(
            "File %s lost its worker %d times; failing it instead of requeueing it again",
            media_file.id,
            count - 1,
        )
        return _fail_file(
            db,
            media_file,
            str(task.id),
            ErrorCategory.RETRIES_EXHAUSTED,
            ErrorCategorizationService.interrupted_message(),
        )
    return _retry_file(
        db,
        media_file,
        str(task.id),
        ErrorCategory.WORKER_LOST,
        task_message=WORKER_LOST_MESSAGE,
        countdown=None,
        attempt_note=f"infrastructure requeue {count}",
    )


def recover_lost_runs(exclude: set[str]) -> int:
    """Re-dispatch (or fail) every in-flight transcription with no lease and nothing queued.

    The reaper's second half (``services/transcription/orphan_reaper.reclaim_orphaned_deliveries``): the run's
    worker is gone and so is its message -- lost with a broker that dropped its data (a cold
    shutdown no longer qualifies: billiard >= 4.3.1 hands the stage back to its queue).
    ``exclude`` holds the runs that still have a message in the broker, unacked or waiting on
    a queue list; the first half puts an unacked stage back and a queued one needs nothing. Only rows quiet for
    ``BROKER_ORPHAN_STALE_SECONDS`` and older than ``TRANSCRIPTION_RECLAIM_GRACE_SECONDS`` are
    considered, so a run between its dispatch commit and its queued marker (whose
    ``updated_at`` may still be NULL) is never mistaken for a lost one (issue #1178). Returns
    how many runs it acted on.
    """
    from datetime import timedelta

    from app.core.task_liveness import RunState
    from app.core.task_liveness import probe_runs

    cutoff = datetime.now(UTC) - timedelta(seconds=task_recovery_config.BROKER_ORPHAN_STALE)
    acted = 0
    with session_scope() as db:
        candidates = quiet_active_transcriptions(
            db, updated_before=cutoff, created_before=_reclaim_cutoff()
        )
        ids = [str(t.id) for t in candidates if str(t.id) not in exclude]
        runs = probe_runs(ids)
        for task in candidates:
            run = runs.get(str(task.id))
            if run is None or run.state != RunState.DEAD:
                continue
            if recover_lost_run(db, task) is not None:
                acted += 1
    return acted
