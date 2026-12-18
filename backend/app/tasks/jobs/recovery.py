"""
Celery tasks for system recovery operations.

This module contains Celery tasks that handle various recovery scenarios,
separated from other utility tasks for better organization.
"""

import logging
from datetime import UTC
from datetime import datetime
from typing import Any

from opensearchpy.exceptions import OpenSearchException
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.celery import celery_app
from app.core.queues import UtilityPriority
from app.core.task_config import task_recovery_config
from app.core.task_liveness import TRANSCRIPTION_TASK_TYPE
from app.core.task_liveness import supersede_run
from app.core.task_policy import DurableTask
from app.core.task_policy import OneShotTask
from app.core.tenancy import UNSCOPED
from app.core.tenancy import OrgScope
from app.db.session_utils import session_scope
from app.models.media import FileStatus
from app.models.media import Task
from app.services.jobs.task_detection_service import task_detection_service
from app.services.jobs.task_recovery_service import task_recovery_service
from app.services.jobs.task_row_supersede import resolve_superseded_task_rows
from app.utils.task_lock import task_lock_manager
from app.utils.task_lock import with_task_lock

logger = logging.getLogger(__name__)


@celery_app.task(
    name="system.startup_recovery",
    base=DurableTask,
    bind=True,
    priority=UtilityPriority.EMERGENCY,
)
@with_task_lock("system_startup_recovery", timeout=900)
def startup_recovery_task(self: Any) -> dict[str, Any]:
    """
    Recovery task to run on system startup to handle files/tasks interrupted by
    system crashes, power outages, or Docker shutdowns.

    This task specifically handles:
    1. Files stuck in PROCESSING state with no active tasks
    2. Tasks that were in progress when system went down
    3. Files that should be retried after system recovery

    Guarded by ``with_task_lock`` (issue #284 A1.15): every API replica dispatches this
    on startup, so on a rollout N replicas each re-dispatched recovery for the SAME
    stuck files — re-queueing the same GPU transcription several times over. The lock
    makes it run once per rollout regardless of replica count.

    Returns:
        Dictionary with summary of recovery actions
    """
    summary: dict[str, int | str] = {
        "abandoned_files_found": 0,
        "abandoned_files_reset": 0,
        "abandoned_files_completed": 0,
        "orphaned_tasks_found": 0,
        "orphaned_tasks_failed": 0,
        "files_retried": 0,
    }

    try:
        with session_scope() as db:
            # Step 1: Handle abandoned files
            abandoned_files, stale_task_ids = task_detection_service.identify_abandoned_files(db)
            summary["abandoned_files_found"] = len(abandoned_files)

            # Mark stale tasks as failed (mutations separated from detection)
            for task_id in stale_task_ids:
                task = db.query(Task).get(task_id)
                if task:
                    # issue #1020: stop the dead run's message if it is ever redelivered
                    # beside the retry dispatched below.
                    if task.task_type == TRANSCRIPTION_TASK_TYPE:
                        supersede_run(str(task.id))
                    task.status = "failed"
                    task.error_message = "Celery task lost after system restart"
                    task.completed_at = datetime.now(UTC)
            if stale_task_ids:
                db.flush()

            reset_stats = task_recovery_service.reset_abandoned_files(db, abandoned_files)
            summary["abandoned_files_reset"] = reset_stats["files_reset"]
            summary["abandoned_files_completed"] = reset_stats["files_completed"]

            # Step 2: Retry abandoned files that were reset (not those that were completed)
            retry_count = 0
            files_to_retry = [
                f
                for f in abandoned_files
                if f.status == FileStatus.PENDING  # Only retry files that were reset to PENDING
            ]
            for media_file in files_to_retry:
                if task_recovery_service.schedule_file_retry(int(media_file.id)):
                    retry_count += 1
            summary["files_retried"] = retry_count

            # Step 3: Handle orphaned tasks
            orphaned_tasks = task_detection_service.identify_orphaned_tasks(db)
            summary["orphaned_tasks_found"] = len(orphaned_tasks)

            failed_count = task_recovery_service.recover_orphaned_tasks(db, orphaned_tasks)
            summary["orphaned_tasks_failed"] = failed_count

            logger.info(
                f"Startup recovery completed: "
                f"Found {summary['abandoned_files_found']} abandoned files, "
                f"reset {summary['abandoned_files_reset']} incomplete files, "
                f"completed {summary['abandoned_files_completed']} finished files, "
                f"failed {summary['orphaned_tasks_failed']} orphaned tasks, "
                f"retried {summary['files_retried']} transcriptions"
            )

    except Exception as e:
        logger.exception(f"Error in startup recovery: {e!s}")
        summary["error"] = str(e)

    return summary


#: A run for a user that is already being recovered waits this long for the holder, then
#: reports itself skipped. Recovering one user's files takes seconds, so the wait covers a
#: double click and the sweep reaching a user mid-request without parking a worker.
USER_RECOVERY_LOCK_WAIT_SECONDS = 60
USER_RECOVERY_LOCK_TIMEOUT_SECONDS = 900
#: A request that found its user's lock held is sent again after this delay, at most
#: ``USER_RECOVERY_MAX_REQUEUES`` times: the holder's lease (above) bounds how long that can last.
USER_RECOVERY_REQUEUE_DELAY_SECONDS = 120
USER_RECOVERY_MAX_REQUEUES = 5


def user_recovery_lock_key(user_id: int) -> str:
    """The lock one user's file recovery holds, whichever route asked for it."""
    return f"system.recover_user_files:user:{user_id}"


def _recover_one_user(
    user_id: int, *, organization_id: OrgScope = UNSCOPED
) -> dict[str, int] | None:
    """Recover one user's problem files under that user's lock; None if it could not be taken.

    The lock is waited for (``redis.lock.Lock`` ``blocking_timeout``) rather than refused: a
    run that starts behind another for the same user then re-reads the files, finds them
    already handled by the holder (the active-task check in ``recover_user_files``), and
    does nothing twice. The files are read AFTER the lock is held so a waiting run never
    acts on a list the holder has already changed. No DB session is held while waiting.
    """
    with task_lock_manager.acquire_lock(
        user_recovery_lock_key(user_id),
        timeout=USER_RECOVERY_LOCK_TIMEOUT_SECONDS,
        blocking_timeout=USER_RECOVERY_LOCK_WAIT_SECONDS,
    ) as acquired:
        if not acquired:
            return None
        with session_scope() as db:
            problem_files = task_detection_service.find_user_problem_files(
                db, user_id, organization_id=organization_id
            )
            stats = task_recovery_service.recover_user_files(db, problem_files)
        return {"files_checked": len(problem_files), **stats}


def _users_with_problem_files() -> list[int]:
    """Owners of files that look stuck, for the all-users sweep."""
    with session_scope() as db:
        files = task_detection_service.find_user_problem_files(db, None, organization_id=UNSCOPED)
        return sorted({int(f.user_id) for f in files})


def _requeue_skipped_users(
    users: list[int], tenant_scoped: bool, organization_id: int | None, requeues: int
) -> list[int]:
    """Send each user's recovery again after a delay; the users it could not send are left out.

    Bounded by ``USER_RECOVERY_MAX_REQUEUES`` so a lock that never frees ends in a report, not a
    loop. A failed send is logged and the user stays in ``users_skipped``.
    """
    if requeues >= USER_RECOVERY_MAX_REQUEUES:
        return []
    sent: list[int] = []
    for uid in users:
        try:
            recover_user_files_task.apply_async(
                kwargs={
                    "user_id": uid,
                    "tenant_scoped": tenant_scoped,
                    "organization_id": organization_id,
                    "requeues": requeues + 1,
                },
                countdown=USER_RECOVERY_REQUEUE_DELAY_SECONDS,
            )
        except Exception:
            logger.exception("Could not send file recovery for user %s again", uid)
        else:
            sent.append(uid)
    return sent


@celery_app.task(
    name="system.recover_user_files",
    base=DurableTask,
    bind=True,
    priority=UtilityPriority.OPERATIONAL,
)
def recover_user_files_task(
    self: Any,
    user_id: int | None = None,
    tenant_scoped: bool = False,
    organization_id: int | None = None,
    requeues: int = 0,
) -> dict[str, Any]:
    """
    Task to recover files for a specific user or all users.
    Useful when a user reports missing/stuck files.

    Locked per user (``user_recovery_lock_key``), like ``system.startup_recovery`` is
    locked as a whole: three API routes send it and it is late-acked, so two runs can
    overlap (a double click, the admin sweep beside a user's own request, a redelivery) and
    each would re-dispatch the same stuck file. A single global key made one user's request
    turn every other user's, and the admin sweep, into a silent no-op; a key per user lets
    different users recover side by side. The all-users sweep takes each user's key in turn,
    so it never works on a user another run holds, and it names the users it could not take
    (``users_skipped``) instead of dropping them.

    Args:
        user_id: If provided, only recover files for this user. Otherwise recover all.
        tenant_scoped: When True, only ``user_id``'s files in tenant
            ``organization_id`` (None = org-less files) are recovered — the
            self-service request path. False is the admin sweep (no tenant gate).
        organization_id: The tenant, when ``tenant_scoped``.
        requeues: How many times this request has already been sent again behind a held lock.

    Returns:
        Dictionary with summary of recovery actions
    """
    summary: dict[str, Any] = {
        "users_processed": 0,
        "files_checked": 0,
        "files_recovered": 0,
        "tasks_retried": 0,
    }
    scope = organization_id if tenant_scoped else UNSCOPED
    users_skipped: list[int] = []

    try:
        user_ids = [user_id] if user_id else _users_with_problem_files()
        for uid in user_ids:
            stats = _recover_one_user(uid, organization_id=scope)
            if stats is None:
                users_skipped.append(uid)
                continue
            summary["users_processed"] += 1
            for key, value in stats.items():
                summary[key] = summary.get(key, 0) + value

        if users_skipped:
            summary["users_skipped"] = users_skipped
            summary["users_requeued"] = _requeue_skipped_users(
                users_skipped, tenant_scoped, organization_id, requeues
            )
            logger.warning(
                "File recovery found users %s held by another recovery after %ss; sent again: %s",
                users_skipped,
                USER_RECOVERY_LOCK_WAIT_SECONDS,
                summary["users_requeued"],
            )
            if user_id:
                summary["skipped"] = True
                summary["reason"] = f"File recovery for user {user_id} is already running"

        logger.info(
            f"User file recovery completed: "
            f"Processed {summary['users_processed']} users, "
            f"checked {summary['files_checked']} files, "
            f"recovered {summary['files_recovered']} files, "
            f"retried {summary['tasks_retried']} tasks"
        )

    except Exception as e:
        logger.exception(f"Error in user file recovery: {e!s}")
        summary["error"] = str(e)

    return summary


@celery_app.task(
    name="system.reclaim_lost_tasks",
    base=OneShotTask,
    bind=True,
    priority=UtilityPriority.OPERATIONAL,
    soft_time_limit=90,
    time_limit=110,
)
@with_task_lock("system.reclaim_lost_tasks", timeout=120)
def reclaim_lost_tasks_task(self: Any) -> dict[str, Any]:
    """Replay idempotent tasks whose worker died mid-run (issue #1067).

    See ``app/core/task_replay.py``. Runs every two minutes; a run lost to a dead worker is
    re-sent within about ``TASK_HEARTBEAT_TTL_SECONDS`` plus one sweep interval.
    """
    from app.services.jobs.lost_task_reclaim import reclaim_lost_tasks

    summary = reclaim_lost_tasks()
    if summary.get("replayed") or summary.get("exhausted"):
        logger.warning("Lost-task sweep: %s", summary)
    return summary


@celery_app.task(
    name="system.reclaim_orphaned_deliveries",
    base=OneShotTask,
    bind=True,
    priority=UtilityPriority.OPERATIONAL,
    soft_time_limit=50,
    time_limit=60,
)
@with_task_lock("system.reclaim_orphaned_deliveries", timeout=60)
def reclaim_orphaned_deliveries_task(self: Any) -> dict[str, Any]:
    """Requeue transcription stages that a dead worker took with it.

    See ``app/core/broker_orphans.py``. Runs every ``BROKER_ORPHAN_SWEEP_INTERVAL_SECONDS``;
    a stage held by a killed worker is back at the front of its queue within about
    ``TRANSCRIPTION_HEARTBEAT_TTL_SECONDS`` plus one sweep, instead of the six-hour
    visibility timeout. Cheap when nothing is lost: one HGETALL/ZRANGE of the broker's
    unacked set plus one MGET of run leases.
    """
    from app.core.broker_orphans import reclaim_orphaned_deliveries

    summary = reclaim_orphaned_deliveries()
    if summary.get("requeued") or summary.get("exhausted") or summary.get("discarded"):
        logger.warning("Orphaned-delivery sweep: %s", summary)
    return summary


def _check_opensearch_health(summary: dict) -> None:
    """Check and repair OpenSearch indices with corrupted HNSW vector segments.

    Runs outside the DB session since it only touches OpenSearch.
    Updates the summary dict in place with repair results.
    """
    try:
        from app.services.opensearch_service import check_and_repair_indices
        from app.services.search.index_health import check_and_repair_chunks_index

        # Two calls, one per layer: the speaker/legacy indices belong to
        # opensearch_service, the chunk plane to services/search (issue #540 —
        # merging them would form a package cycle; see index_health's docstring).
        repaired_indices = check_and_repair_indices() + check_and_repair_chunks_index()
        if repaired_indices:
            summary["opensearch_indices_repaired"] = repaired_indices
            logger.info(
                f"OpenSearch index repair: repaired {len(repaired_indices)} indices: "
                f"{', '.join(repaired_indices)}"
            )
    except (OpenSearchException, OSError) as os_err:
        summary["opensearch_health_error"] = str(os_err)
        logger.warning(f"OpenSearch health check failed (non-fatal): {os_err}", exc_info=True)


def _sweep_superseded_rows(db: Session, summary: dict[str, Any]) -> None:
    """Resolve rows a newer completed run has superseded; its failure must not stop recovery."""
    # Step 0: Resolve rows a newer completed run of the same step has superseded
    # (issue #1185). First, so the stuck-task step below never "recovers" a row whose
    # step already finished. Its failure must not take the rest of recovery with it.
    try:
        sweep = resolve_superseded_task_rows(db)
        summary["superseded_task_rows_found"] = sweep["found"]
        summary["superseded_task_rows_resolved"] = sweep["resolved"]
    except SQLAlchemyError as sweep_err:
        db.rollback()
        summary["superseded_task_rows_error"] = str(sweep_err)
        logger.exception(f"Superseded task row sweep failed (non-fatal): {sweep_err}")


def _recover_stuck_tasks_and_inconsistent_files(db: Session, summary: dict[str, Any]) -> None:
    """Steps 1-2: stuck task rows, then media files in an inconsistent state."""
    # Step 1: Identify and recover stuck tasks
    stuck_tasks = task_detection_service.identify_stuck_tasks(db)
    summary["stuck_tasks_found"] = len(stuck_tasks)

    recovered_count = 0
    for task in stuck_tasks:
        if task_recovery_service.recover_stuck_task(db, task):
            recovered_count += 1

    summary["stuck_tasks_recovered"] = recovered_count

    # Step 2: Identify and fix inconsistent media files
    inconsistent_files = task_detection_service.identify_inconsistent_media_files(db)
    summary["inconsistent_files_found"] = len(inconsistent_files)

    fixed_count = 0
    for media_file in inconsistent_files:
        if task_recovery_service.fix_inconsistent_media_file(db, media_file):
            fixed_count += 1

    summary["inconsistent_files_fixed"] = fixed_count


def _recover_stuck_files(db: Session, summary: dict[str, Any]) -> None:
    """Steps 3-3.6: files stuck without a live Celery task, stuck downloads, stranded claims."""
    # Step 3: Identify and recover files stuck without active Celery tasks
    stuck_files_without_celery = (
        task_detection_service.identify_stuck_files_without_active_celery_tasks(db)
    )
    summary["stuck_files_without_celery_found"] = len(stuck_files_without_celery)

    if stuck_files_without_celery:
        recovery_stats = task_recovery_service.recover_stuck_files_without_celery_tasks(
            db, stuck_files_without_celery
        )
        summary["stuck_files_without_celery_recovered"] = recovery_stats["files_recovered"]
        logger.info(
            f"Recovered {recovery_stats['files_recovered']} stuck files without active Celery tasks"
        )

    # Step 3.5: Identify and recover files stuck in DOWNLOADING status
    stuck_downloading_files = task_detection_service.identify_stuck_downloading_files(db)
    summary["stuck_downloading_found"] = len(stuck_downloading_files)

    if stuck_downloading_files:
        download_recovery_stats = task_recovery_service.recover_stuck_downloading_files(
            db, stuck_downloading_files
        )
        summary["stuck_downloading_recovered"] = download_recovery_stats["files_recovered"]
        logger.info(
            f"Download Recovery: Found {len(stuck_downloading_files)} stuck files, "
            f"recovered {download_recovery_stats['files_recovered']}, "
            f"retried {download_recovery_stats['tasks_retried']}"
        )

    # Step 3.6: playlist downloads claimed but never sent (a worker lost in between, #1159)
    stranded = task_detection_service.identify_stranded_playlist_dispatches(db)
    summary["stranded_playlist_dispatches_found"] = len(stranded)
    if stranded:
        from app.tasks.media_sources.media_playlist_processing import (
            resend_stranded_playlist_downloads,
        )

        summary["stranded_playlist_dispatches_resent"] = resend_stranded_playlist_downloads(
            db, stranded
        )


def _recover_oom_and_retriable_errors(db: Session, summary: dict[str, Any]) -> None:
    """Steps 4-5: OOM-failed files, then retriable ERROR files in staggered batches."""
    # Step 4: Identify and recover files with OOM errors
    if task_recovery_config.OOM_RETRY_ENABLED:
        oom_files = task_detection_service.identify_oom_error_files(db)
        summary["oom_files_found"] = len(oom_files)

        if oom_files:
            oom_stats = task_recovery_service.recover_oom_error_files(db, oom_files)
            summary["oom_files_retried"] = oom_stats["files_retried"]
            summary["oom_files_exhausted"] = oom_stats["files_exhausted"]
            logger.info(
                f"OOM Recovery: Found {len(oom_files)} files, "
                f"retried {oom_stats['files_retried']}, "
                f"exhausted {oom_stats['files_exhausted']}"
            )

    # Step 5: Identify and recover retriable ERROR files (staggered batches)
    # YouTube downloads use a strict per-cycle cap to stay within
    # rate limits and avoid bans.  Transcription retries are less
    # sensitive so they get a larger batch.
    from app.services.media_sources.youtube_policy import get_youtube_policy

    yt_batch = get_youtube_policy(db).recovery_batch_size  # default 3
    transcription_batch = 20

    yt_retries, tx_retries = task_detection_service.identify_retriable_error_files_split(
        db,
        youtube_batch_size=yt_batch,
        transcription_batch_size=transcription_batch,
    )
    all_retriable = yt_retries + tx_retries
    summary["retriable_errors_found"] = len(all_retriable)
    summary["retriable_youtube_found"] = len(yt_retries)
    summary["retriable_errors_retried"] = 0

    if all_retriable:
        retry_stats = task_recovery_service.recover_retriable_error_files(db, all_retriable)
        summary["retriable_errors_retried"] = retry_stats["files_retried"]
        logger.info(
            f"Error Retry: Found {len(yt_retries)} YouTube + "
            f"{len(tx_retries)} transcription retriable files, "
            f"retried {retry_stats['files_retried']}, "
            f"failed {retry_stats['files_failed']}"
        )


def _recover_stale_pending_llm_and_false_positive(db: Session, summary: dict[str, Any]) -> None:
    """Steps 5.5-5.7: unrecoverable PENDING downloads, stuck LLM tasks, false-positive failures."""
    # Step 5.5: Mark PENDING files with unrecoverable download errors as ERROR
    stuck_pending_downloads = task_detection_service.identify_stuck_pending_download_files(db)
    summary["stuck_pending_downloads_found"] = len(stuck_pending_downloads)

    if stuck_pending_downloads:
        pending_stats = task_recovery_service.recover_stuck_pending_download_files(
            db, stuck_pending_downloads
        )
        summary["stuck_pending_downloads_marked_error"] = pending_stats["files_marked_error"]
        logger.info(
            f"Stuck PENDING Recovery: Found {len(stuck_pending_downloads)} files with "
            f"unrecoverable download errors, marked {pending_stats['files_marked_error']} as ERROR"
        )

    # Step 5.6: Mark stuck LLM tasks (in_progress > 6 hours) as failed
    stuck_llm_tasks = task_detection_service.identify_stuck_llm_tasks(db)
    summary["stuck_llm_tasks_found"] = len(stuck_llm_tasks)

    if stuck_llm_tasks:
        llm_stats = task_recovery_service.recover_stuck_llm_tasks(db, stuck_llm_tasks)
        summary["stuck_llm_tasks_marked_failed"] = llm_stats["tasks_marked_failed"]
        logger.info(
            f"Stuck LLM Task Recovery: Found {len(stuck_llm_tasks)} tasks stuck > 6 hours, "
            f"marked {llm_stats['tasks_marked_failed']} as failed"
        )

    # Step 5.7: Reset false-positive failed tasks for retry
    false_positive_tasks = task_detection_service.identify_false_positive_failed_tasks(db)
    summary["false_positive_tasks_found"] = len(false_positive_tasks)

    if false_positive_tasks:
        fp_stats = task_recovery_service.recover_false_positive_failed_tasks(
            db, false_positive_tasks
        )
        summary["false_positive_tasks_reset"] = fp_stats["tasks_reset"]
        logger.info(
            f"False-Positive Task Recovery: Found {len(false_positive_tasks)} tasks "
            f"falsely marked failed, reset {fp_stats['tasks_reset']} for retry"
        )


def _recover_incomplete_post_transcription(db: Session, summary: dict[str, Any]) -> None:
    """Step 6: COMPLETED files whose post-transcription processing is incomplete."""
    # Step 6: Recover COMPLETED files with incomplete post-transcription processing
    incomplete_files = task_detection_service.identify_incomplete_post_transcription_files(
        db, batch_size=10
    )
    summary["incomplete_post_transcription_found"] = len(incomplete_files)

    if incomplete_files:
        post_stats = task_recovery_service.recover_incomplete_post_transcription_files(
            db, incomplete_files
        )
        summary["post_transcription_tasks_dispatched"] = post_stats["total_tasks_dispatched"]
        logger.info(
            f"Post-transcription recovery: Found {len(incomplete_files)} incomplete files, "
            f"dispatched {post_stats['total_tasks_dispatched']} tasks"
        )


def _redrive_engine_role_waiters(db: Session, summary: dict[str, Any]) -> None:
    """Step 7: re-queue tasks parked as waiting on an engine role that now reports ready."""
    from app.services.engine_roles.redrive import redrive_waiting
    from app.tasks.engine_roles.engine_role_targets import redrive_targets

    result = redrive_waiting(db, redrive_targets())
    summary["engine_role_redriven"] = result["redriven"]
    summary["engine_role_gave_up"] = result["gave_up"]
    summary["engine_role_still_waiting"] = result["still_waiting"]


def _log_health_check_summary(summary: dict[str, Any]) -> None:
    """Log the one-line summary of what the periodic health check did."""
    # Log summary
    logger.info(
        f"Periodic health check completed: "
        f"Resolved {summary['superseded_task_rows_resolved']} superseded task rows; "
        f"Found {summary['stuck_tasks_found']} stuck tasks, recovered {summary['stuck_tasks_recovered']}; "
        f"Found {summary['inconsistent_files_found']} inconsistent files, fixed {summary['inconsistent_files_fixed']}; "
        f"Found {summary['stuck_files_without_celery_found']} stuck files without Celery tasks, recovered {summary['stuck_files_without_celery_recovered']}; "
        f"Found {summary['stuck_downloading_found']} stuck downloads, recovered {summary['stuck_downloading_recovered']}; "
        f"Found {summary['stranded_playlist_dispatches_found']} stranded playlist downloads, re-sent {summary['stranded_playlist_dispatches_resent']}; "
        f"Found {summary['oom_files_found']} OOM error files, retried {summary['oom_files_retried']}, exhausted {summary['oom_files_exhausted']}; "
        f"Found {summary['retriable_errors_found']} retriable errors, retried {summary['retriable_errors_retried']}; "
        f"Found {summary['stuck_pending_downloads_found']} stuck PENDING downloads, marked {summary['stuck_pending_downloads_marked_error']} as ERROR; "
        f"Found {summary['stuck_llm_tasks_found']} stuck LLM tasks, marked {summary['stuck_llm_tasks_marked_failed']} as failed; "
        f"Found {summary['false_positive_tasks_found']} false-positive tasks, reset {summary['false_positive_tasks_reset']}; "
        f"Found {summary['incomplete_post_transcription_found']} incomplete post-transcription files, dispatched {summary['post_transcription_tasks_dispatched']} tasks"
        f"; engine-role waiters re-queued {summary['engine_role_redriven']}, "
        f"gave up {summary['engine_role_gave_up']}, "
        f"still waiting {summary['engine_role_still_waiting']}"
        f"; OpenSearch indices repaired: {summary['opensearch_indices_repaired']}"
    )


@celery_app.task(
    name="system.health_check",
    base=DurableTask,
    bind=True,
    priority=UtilityPriority.OPERATIONAL,
    soft_time_limit=task_recovery_config.HEALTH_CHECK_MAX_RUNTIME - 30,
    time_limit=task_recovery_config.HEALTH_CHECK_MAX_RUNTIME,
)
@with_task_lock("system.health_check", timeout=task_recovery_config.HEALTH_CHECK_MAX_RUNTIME)
def periodic_health_check_task(self: Any) -> dict[str, Any]:
    """
    Periodic task to check for stuck tasks and inconsistent media files.

    This task runs on a schedule to identify and recover:
    1. Tasks that are stuck in processing or pending state
    2. Media files with inconsistent states
    3. Files stuck in processing without active Celery tasks
    4. Files that failed with GPU Out-of-Memory errors (OOM)

    Returns:
        Dictionary with summary of actions taken
    """
    summary = {
        "superseded_task_rows_found": 0,
        "superseded_task_rows_resolved": 0,
        "stuck_tasks_found": 0,
        "stuck_tasks_recovered": 0,
        "inconsistent_files_found": 0,
        "inconsistent_files_fixed": 0,
        "stuck_files_without_celery_found": 0,
        "stuck_files_without_celery_recovered": 0,
        "stuck_downloading_found": 0,
        "stuck_downloading_recovered": 0,
        "stranded_playlist_dispatches_found": 0,
        "stranded_playlist_dispatches_resent": 0,
        "oom_files_found": 0,
        "oom_files_retried": 0,
        "oom_files_exhausted": 0,
        "retriable_errors_found": 0,
        "retriable_errors_retried": 0,
        "stuck_pending_downloads_found": 0,
        "stuck_pending_downloads_marked_error": 0,
        "stuck_llm_tasks_found": 0,
        "stuck_llm_tasks_marked_failed": 0,
        "false_positive_tasks_found": 0,
        "false_positive_tasks_reset": 0,
        "incomplete_post_transcription_found": 0,
        "post_transcription_tasks_dispatched": 0,
        "engine_role_redriven": 0,
        "engine_role_gave_up": 0,
        "engine_role_still_waiting": 0,
        "opensearch_indices_repaired": [],
    }

    try:
        with session_scope() as db:
            _sweep_superseded_rows(db, summary)
            _recover_stuck_tasks_and_inconsistent_files(db, summary)
            _recover_stuck_files(db, summary)
            _recover_oom_and_retriable_errors(db, summary)
            _recover_stale_pending_llm_and_false_positive(db, summary)
            _recover_incomplete_post_transcription(db, summary)
            _redrive_engine_role_waiters(db, summary)
            _log_health_check_summary(summary)

    except Exception as e:
        logger.exception(f"Error in periodic health check: {e!s}")
        summary["error"] = str(e)

    # Step 8: Check and repair OpenSearch indices (corrupted HNSW vector segments)
    _check_opensearch_health(summary)

    return summary
