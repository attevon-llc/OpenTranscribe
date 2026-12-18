"""
Celery tasks for file cleanup and system maintenance.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import TYPE_CHECKING
from typing import Any
from zoneinfo import ZoneInfo

from minio.error import MinioException
from urllib3.exceptions import HTTPError as Urllib3HTTPError

from app.core.celery import celery_app
from app.core.exceptions import StorageError
from app.core.queues import UtilityPriority
from app.core.task_policy import OneShotTask
from app.db.session_utils import session_scope
from app.services.files.file_cleanup_cycle import cleanup_service
from app.utils.time_format import age_seconds

if TYPE_CHECKING:
    from sqlalchemy.orm import Session
    from sqlalchemy.sql.elements import ColumnElement

logger = logging.getLogger(__name__)

#: What ``object_exists_and_size`` (a raw client call) can raise: an S3 error reply or a
#: transport failure. ``delete_file`` is different: it raises ``StorageError``. Anything else
#: is a programming error and propagates.
_STAT_ERRORS = (MinioException, Urllib3HTTPError, OSError)

#: Slowest upload rate the orphan sweeper assumes a real client can sustain
#: (~1.1 Mbit/s). A PENDING row younger than ``file_size`` at this rate may still
#: be an upload in flight, so it is left alone: the browser multipart path accepts
#: objects up to 15 GB, which no fixed 30-minute window can cover.
_MIN_UPLOAD_THROUGHPUT_BYTES_PER_MINUTE = 8 * 1024 * 1024

#: Hard cap on that derived window, so a wrong ``file_size`` cannot make a row
#: permanently un-sweepable.
_MAX_UPLOAD_GRACE_MINUTES = 48 * 60

#: Hour used when ``files.retention_run_time`` cannot be parsed. Matches the
#: ``"02:00"`` default in ``system_settings_service.get_retention_config``.
_DEFAULT_RETENTION_HOUR = 2


@celery_app.task(
    bind=True,
    name="cleanup.run_periodic_cleanup",
    base=OneShotTask,
    priority=UtilityPriority.ROUTINE,
)
def run_periodic_cleanup(self: Any) -> dict[str, Any]:
    """
    Periodic task to clean up stuck files and maintain system health.

    This task should be run regularly (e.g., every 30 minutes) to:
    - Detect and recover stuck files
    - Mark orphaned files for cleanup
    - Generate system health reports
    """
    try:
        logger.info("Starting periodic cleanup cycle")

        # Run the cleanup cycle
        results = cleanup_service.run_cleanup_cycle()

        # Log results
        logger.info(
            f"Periodic cleanup completed: "
            f"checked {results['stuck_files_checked']} files, "
            f"recovered {results['files_recovered']}, "
            f"marked {results['files_marked_orphaned']} as orphaned"
        )

        if results["cleanup_errors"]:
            logger.warning(
                f"Cleanup had {len(results['cleanup_errors'])} errors: {results['cleanup_errors']}"
            )

        if results["recommendations"]:
            logger.info(f"System health recommendations: {results['recommendations']}")

        return results

    except Exception as e:
        logger.error(f"Critical error in periodic cleanup: {e}")
        # Don't retry automatically to avoid infinite loops
        raise self.retry(countdown=3600, max_retries=3) from e  # Retry in 1 hour


@celery_app.task(
    bind=True, name="cleanup.deep_cleanup", base=OneShotTask, priority=UtilityPriority.BACKGROUND
)
def run_deep_cleanup(self: Any, dry_run: bool = False) -> dict[str, Any]:
    """
    Deep cleanup task for removing orphaned files (admin-triggered).

    Args:
        dry_run: If True, only preview what would be cleaned up
    """
    try:
        logger.info(f"Starting deep cleanup (dry_run={dry_run})")

        with session_scope() as db:
            # Force cleanup of orphaned files
            results = cleanup_service.force_cleanup_orphaned_files(db, dry_run=dry_run)

            logger.info(
                f"Deep cleanup completed: "
                f"eligible: {results['eligible_for_deletion']}, "
                f"deleted: {results['successfully_deleted']}, "
                f"errors: {len(results['deletion_errors'])}"
            )

            if results["deletion_errors"]:
                logger.error(f"Deep cleanup errors: {results['deletion_errors']}")

            return results

    except Exception as e:
        logger.error(f"Critical error in deep cleanup: {e}")
        raise


@celery_app.task(
    bind=True, name="cleanup.health_check", base=OneShotTask, priority=UtilityPriority.OPERATIONAL
)
def system_health_check(self: Any) -> dict[str, Any]:
    """
    Generate a system health report.
    """
    try:
        logger.info("Running system health check")

        with session_scope() as db:
            stats = cleanup_service.get_cleanup_statistics(db)

            logger.info(
                f"System health check completed: "
                f"health_score={stats['health_score']}, "
                f"stuck_files={stats['stuck_files_detected']}, "
                f"cleanup_eligible={stats['files_eligible_for_cleanup']}"
            )

            # Log warnings for poor health
            if stats["health_score"] in ["poor", "fair"]:
                logger.warning(
                    f"System health is {stats['health_score']}. "
                    f"Consider running manual cleanup or investigating issues."
                )

            return stats

    except Exception as e:
        logger.error(f"Error in system health check: {e}")
        raise


@celery_app.task(
    bind=True,
    name="cleanup.emergency_recovery",
    base=OneShotTask,
    priority=UtilityPriority.EMERGENCY,
)
def emergency_file_recovery(self: Any, file_uuids: list) -> dict[str, Any]:
    """
    Emergency recovery task for specific files (admin-triggered).

    Args:
        file_uuids: List of file UUIDs to attempt recovery on
    """
    from app.services.access.uuid_helpers import get_file_by_uuid

    try:
        logger.info(f"Starting emergency recovery for files: {file_uuids}")

        results: dict[str, Any] = {
            "files_processed": len(file_uuids),
            "recovered": 0,
            "failed": 0,
            "errors": [],
        }

        with session_scope() as db:
            from app.services.jobs.stuck_file_recovery import recover_stuck_file

            for file_uuid in file_uuids:
                try:
                    # Convert UUID to internal ID
                    media_file = get_file_by_uuid(db, file_uuid)
                    file_id = int(media_file.id)

                    success = recover_stuck_file(db, file_id)
                    if success:
                        results["recovered"] += 1
                        logger.info(f"Successfully recovered file {file_id}")
                    else:
                        results["failed"] += 1
                        logger.warning(f"Failed to recover file {file_id}")
                except Exception as e:
                    results["failed"] += 1
                    error_msg = f"Error recovering file {file_uuid}: {e!s}"
                    results["errors"].append(error_msg)
                    logger.exception(error_msg)

            logger.info(
                f"Emergency recovery completed: "
                f"processed {results['files_processed']}, "
                f"recovered {results['recovered']}, "
                f"failed {results['failed']}"
            )

            return results

    except Exception as e:
        logger.exception(f"Critical error in emergency recovery: {e}")
        raise


def _upload_grace_minutes(file_size: int | None, base_minutes: int) -> int:
    """How long a PENDING row of this size must be left alone.

    Args:
        file_size: Declared upload size in bytes, if known.
        base_minutes: The sweeper's floor (``max_age_minutes``).

    Returns:
        The larger of the floor and the time this many bytes needs at
        :data:`_MIN_UPLOAD_THROUGHPUT_BYTES_PER_MINUTE`, capped at
        :data:`_MAX_UPLOAD_GRACE_MINUTES`.
    """
    if not file_size or file_size <= 0:
        return base_minutes
    needed = math.ceil(file_size / _MIN_UPLOAD_THROUGHPUT_BYTES_PER_MINUTE)
    return min(max(base_minutes, needed), _MAX_UPLOAD_GRACE_MINUTES)


@celery_app.task(
    bind=True,
    name="cleanup.orphan_upload_sweeper",
    base=OneShotTask,
    priority=UtilityPriority.ROUTINE,
)
def orphan_upload_sweeper(self: Any, max_age_minutes: int = 30) -> dict[str, int]:
    """Delete PENDING MediaFile rows abandoned before MinIO finished storing.

    A client disconnect mid-upload (or a prepare_upload call that never
    got a complete_upload) leaves a PENDING row that will never make
    progress. This sweeper looks for PENDING rows older than
    ``max_age_minutes`` and, per row:

    - **skips it while the upload could still be in flight.** A browser
      multipart upload may legitimately run for hours (the ceiling is 15 GB),
      and it holds its row at PENDING the whole time, so the window is derived
      from the declared ``file_size`` — see :func:`_upload_grace_minutes`. A
      fixed 30 minutes deleted the row, and the object, out from under a
      running upload.
    - **requires POSITIVE confirmation from storage that the object is absent
      before touching the row at all.** ``status == PENDING`` and old is not,
      by itself, proof the upload never completed: an extended MinIO/DB outage
      can hold ``/files/complete``'s own verification (B1) hostage for far
      longer than one sweep interval, so a row can sit PENDING long past its
      grace window even though the browser's PUT already landed the bytes.
      Only :func:`~app.services.minio_service.object_exists_and_size` returning
      ``None`` (a confirmed ``NoSuchKey``) counts as "the object is gone" — a
      real object (upload landed, ``/complete`` just never ran) or a storage
      error (can't tell either way) both leave the row untouched this pass, the
      same confirmed-absence contract B1 gave that function's other callers.
    - **deletes the DB row FIRST, re-checking that it is still PENDING**, and
      only then the MinIO object. The old order deleted the object first, so a
      row that completed between the scan and the delete — or a row whose own
      delete failed — was left pointing at storage that no longer existed: a
      file the user still sees and can never open. The status re-check is the
      race guard; ``SELECT … FOR UPDATE SKIP LOCKED`` steps aside from a
      concurrent ``complete_upload``.

    Scheduled every 15 minutes via ``celery_app.conf.beat_schedule``.

    Args:
        max_age_minutes: Floor for the per-row window. Raise for noisy test
            environments; lower for tight dedup requirements.

    Returns:
        ``deleted_rows``, ``deleted_objects``, ``skipped_in_progress``,
        ``skipped_uncertain`` and ``errors``.
    """
    from app.models.media import FileStatus
    from app.models.media import MediaFile
    from app.services.storage.minio_service import delete_file
    from app.services.storage.minio_service import object_exists_and_size

    base_minutes = max(1, int(max_age_minutes))
    cutoff = datetime.now(UTC) - timedelta(minutes=base_minutes)
    deleted_rows = 0
    deleted_objects = 0
    skipped_in_progress = 0
    skipped_uncertain = 0
    errors = 0

    try:
        with session_scope() as db:
            stale: list[MediaFile] = (
                db.query(MediaFile)
                .filter(
                    MediaFile.status == FileStatus.PENDING,
                    MediaFile.upload_time < cutoff,
                )
                .all()
            )

            for media_file in stale:
                file_id = int(media_file.id)
                storage_path = media_file.storage_path or ""
                age_s = age_seconds(media_file.upload_time)
                age = None if age_s is None else age_s / 60.0
                grace = _upload_grace_minutes(media_file.file_size, base_minutes)
                if age is not None and age < grace:
                    skipped_in_progress += 1
                    logger.debug(
                        f"orphan_upload_sweeper: file {file_id} is {age:.0f} min old and its "
                        f"size allows {grace} min — could still be uploading, skipping"
                    )
                    continue

                if storage_path:
                    try:
                        minio_size = object_exists_and_size(storage_path)
                    except _STAT_ERRORS as stat_err:
                        skipped_uncertain += 1
                        logger.warning(
                            f"orphan_upload_sweeper: could not confirm object absence for "
                            f"file {file_id} at {storage_path} ({stat_err}); leaving it for "
                            "the next sweep rather than risk deleting a completed upload",
                            exc_info=True,
                        )
                        continue
                    if minio_size is not None:
                        skipped_uncertain += 1
                        logger.warning(
                            f"orphan_upload_sweeper: file {file_id} is PENDING and past its "
                            f"grace window, but {storage_path} exists in storage "
                            f"({minio_size} bytes) — /complete likely never ran to finish; "
                            "leaving the row alone rather than deleting a real upload"
                        )
                        continue

                try:
                    # Re-read under a row lock and confirm the row is STILL pending;
                    # complete_upload may have finished it since the scan above.
                    pending = (
                        db.query(MediaFile)
                        .filter(
                            MediaFile.id == file_id,
                            MediaFile.status == FileStatus.PENDING,
                        )
                        .with_for_update(skip_locked=True)
                        .first()
                    )
                    if pending is None:
                        skipped_in_progress += 1
                        logger.info(
                            f"orphan_upload_sweeper: file {file_id} is no longer pending "
                            "(or is locked by an active upload), leaving it alone"
                        )
                        continue

                    db.delete(pending)
                    db.commit()
                    deleted_rows += 1
                except Exception as row_err:
                    errors += 1
                    db.rollback()
                    logger.exception(f"orphan_upload_sweeper failed on file {file_id}: {row_err}")
                    continue

                # The row is gone; the object is now unreachable garbage. A missing
                # object is the common case — the client never made it to the PUT.
                if storage_path:
                    try:
                        delete_file(storage_path)
                        deleted_objects += 1
                    except StorageError as obj_err:
                        logger.debug(
                            f"orphan_upload_sweeper: {storage_path} not deletable "
                            f"({obj_err}); its row is already gone",
                            exc_info=True,
                        )
    except Exception as e:
        logger.exception(f"orphan_upload_sweeper error: {e}")
        errors += 1

    if deleted_rows or deleted_objects or errors or skipped_in_progress or skipped_uncertain:
        logger.info(
            f"orphan_upload_sweeper: removed {deleted_rows} row(s), "
            f"{deleted_objects} object(s), skipped {skipped_in_progress} in-progress, "
            f"{skipped_uncertain} uncertain, {errors} error(s) (cutoff={cutoff.isoformat()})"
        )
    return {
        "deleted_rows": deleted_rows,
        "deleted_objects": deleted_objects,
        "skipped_in_progress": skipped_in_progress,
        "skipped_uncertain": skipped_uncertain,
        "errors": errors,
    }


@celery_app.task(
    bind=True, name="cleanup.scratch_janitor", base=OneShotTask, priority=UtilityPriority.ROUTINE
)
def scratch_janitor(self: Any, ttl_seconds: int | None = None) -> dict[str, int]:
    """Purge stale per-file directories from the shared scratch volume.

    A crashed pipeline (OOM, worker restart, SIGKILL) can leave the
    ``audio.wav`` in scratch even though nothing will ever read it.
    This janitor sweeps any ``{file_uuid}/`` directory older than the
    TTL — well past the longest typical pipeline wall-clock — so the
    volume can't fill up over time.

    Scheduled hourly via ``celery_app.conf.beat_schedule``.
    """
    from app.utils.scratch_volume import DEFAULT_TTL_SECONDS
    from app.utils.scratch_volume import sweep_expired

    ttl = ttl_seconds if ttl_seconds is not None else DEFAULT_TTL_SECONDS
    removed, errors = sweep_expired(ttl)
    if removed or errors:
        logger.info(
            f"scratch_janitor: removed {removed} stale dir(s), {errors} error(s) (ttl={ttl}s)"
        )
    return {"removed": removed, "errors": errors, "ttl_seconds": ttl}


def _scheduled_retention_hour(run_time: Any) -> int:
    """Parse ``files.retention_run_time`` (``"HH:MM"``) into an hour.

    Args:
        run_time: The configured value, whatever type it came back as.

    Returns:
        The hour 0-23, or :data:`_DEFAULT_RETENTION_HOUR` when the value cannot
        be parsed. A malformed value used to raise out of the guard block into
        the task's catch-all handler, which Celery recorded as SUCCESS — so one
        bad settings row silently stopped retention for good.
    """
    try:
        hour = int(str(run_time).split(":")[0])
    except (TypeError, ValueError):
        hour = -1
    if not 0 <= hour <= 23:
        logger.error(
            f"cleanup_expired_files: files.retention_run_time is {run_time!r}, which is not "
            f"HH:MM — falling back to {_DEFAULT_RETENTION_HOUR:02d}:00. Fix the setting."
        )
        return _DEFAULT_RETENTION_HOUR
    return hour


def retention_guard_pred() -> ColumnElement[bool]:
    """Rows the retention sweep may never select, whatever their age (shared with the preview).

    Held (``hold_guard``), quarantined (takedown evidence, issue #664) and trashed rows
    (issue #1101). Retention keeps HARD-deleting at N days (owner decision OD-1 B), but a file
    already in the trash belongs to the trash's own purge: retention taking it would shorten
    the window a person was promised for undoing their delete.
    """
    from sqlalchemy import and_

    from app.models.media import MediaFile
    from app.services.holds.hold_guard import not_held_pred

    return and_(
        not_held_pred(),
        MediaFile.is_quarantined.is_(False),
        MediaFile.deleted_at.is_(None),
    )


def _select_expired_files(
    db: Session,
    config: dict,
    cutoff: datetime,
    query_cutoff: datetime,
    resolve_retention_days: Callable[[int | None], int | None],
) -> list[tuple[int, str]]:
    """Return ``(file_id, file_uuid)`` for every file past its effective retention.

    Plain tuples, never ``MediaFile`` instances: the deletion phase runs with no
    session open, and an escaping instance would lazy-load (reopening a
    transaction) the moment ``purge_media_file`` touched it.

    **A file under legal hold, in quarantine or in the trash is never a candidate**
    (issues #664, #1101; :func:`retention_guard_pred`). ``status`` alone is not a durable guard for either: a quarantined
    file keeps its processing status on purpose (so a release restores it
    verbatim), and ``tasks/transcription/storage`` writes ``COMPLETED`` plus a
    fresh ``completed_at`` unconditionally when transcription finishes — so a
    file quarantined *while it was still transcribing* would land in this
    candidate set with its retention clock started at that write. Both flags are
    ``NOT NULL DEFAULT false``, so ``is_(False)`` is exact rather than
    three-valued. ``purge_media_file`` refuses a held file as well; this
    predicate is the efficient filter, that one is the fail-closed backstop.
    """
    from app.models.media import FileStatus
    from app.models.media import MediaFile
    from app.services.organizations.tenant_limits import RetentionResolverError

    eligible_statuses = [FileStatus.COMPLETED.value]
    if config["delete_error_files"]:
        eligible_statuses.append(FileStatus.ERROR.value)

    candidates = (
        db.query(
            MediaFile.id,
            MediaFile.uuid,
            MediaFile.organization_id,
            MediaFile.completed_at,
            MediaFile.upload_time,
        )
        .filter(
            MediaFile.status.in_(eligible_statuses),
            retention_guard_pred(),
            ((MediaFile.completed_at.isnot(None)) & (MediaFile.completed_at < query_cutoff))
            | ((MediaFile.completed_at.is_(None)) & (MediaFile.upload_time < query_cutoff)),
        )
        .all()
    )
    logger.info(f"cleanup_expired_files: found {len(candidates)} candidate file(s)")

    expired: list[tuple[int, str]] = []
    outage_logged = False  # the cause's traceback is logged once per pass
    for file_id, file_uuid, organization_id, completed_at, upload_time in candidates:
        # Expire against the file's EFFECTIVE retention: per-org override (cloud), else global.
        try:
            override = resolve_retention_days(organization_id)
        except RetentionResolverError as exc:
            cause = None if outage_logged else (exc.__cause__ or exc)
            outage_logged = True
            logger.warning("cleanup: keeping file %s, retention unknown", file_id, exc_info=cause)
            continue
        file_cutoff = cutoff if override is None else datetime.now(UTC) - timedelta(days=override)
        ref = completed_at or upload_time
        if ref is not None and ref < file_cutoff:
            expired.append((int(file_id), str(file_uuid)))
    return expired


def _purge_expired_files(expired: list[tuple[int, str]]) -> tuple[int, int]:
    """Delete each expired file in its **own short session**. Returns (deleted, failed).

    ``purge_media_file`` deletes from object storage and OpenSearch before it
    commits the row, so it needs a session — but it needs it for ONE file. The
    previous shape held a single transaction across the whole pass, i.e. across
    every one of those round trips for every expired file at once.
    """
    from app.services.files.file_cleanup_service import auto_delete_media_file
    from app.services.files.file_cleanup_service import scrub_deferred_citations

    destroyed: list[str] = []
    try:
        deleted, failed = _purge_expired_loop(expired, auto_delete_media_file, destroyed)
    finally:
        # One chat_message scan for the whole pass, not per file (issue #1337).
        scrub_deferred_citations(destroyed)
    return deleted, failed


def _purge_expired_loop(
    expired: list[tuple[int, str]], auto_delete_media_file: Any, destroyed: list[str]
) -> tuple[int, int]:
    from app.models.media import MediaFile

    deleted = 0
    failed = 0
    for file_id, file_uuid in expired:
        try:
            with session_scope() as db:
                # Eager-load speakers to avoid N+1 queries when
                # auto_delete_media_file iterates file.speakers.
                from sqlalchemy.orm import selectinload

                media_file = (
                    db.query(MediaFile)
                    .options(selectinload(MediaFile.speakers))
                    .filter(MediaFile.id == file_id)
                    .first()
                )
                if media_file is None:
                    continue
                result = auto_delete_media_file(db, media_file, defer_citation_scrub=destroyed)
        except Exception as e:  # one bad file must not abort the pass
            failed += 1
            logger.exception(
                f"cleanup_expired_files: failed to delete file id={file_id} uuid={file_uuid}: {e}"
            )
            continue

        if result["deleted"]:
            deleted += 1
            logger.info(f"cleanup_expired_files: deleted file id={file_id} uuid={file_uuid}")
        else:
            failed += 1
            logger.error(
                f"cleanup_expired_files: failed to delete file id={file_id} "
                f"uuid={file_uuid}: {result.get('error')}"
            )
    return deleted, failed


@celery_app.task(name="cleanup_expired_files", base=OneShotTask, priority=UtilityPriority.ROUTINE)
def cleanup_expired_files(force: bool = False) -> dict[str, Any]:
    """
    Delete media files that have exceeded the configured retention window.

    Reads retention configuration from system settings, checks whether the
    task is scheduled to run in the current hour (unless force=True), and
    deletes all eligible completed (and optionally error-status) files whose
    age exceeds the configured retention_days threshold.

    Args:
        force: When True, skip the enabled/hour/already-ran-today guards and
               execute the deletion pass unconditionally. A forced run does
               **not** stamp ``files.retention_last_run``: that field is what the
               already-ran-today guard reads, so an admin pressing "run now"
               used to cancel the day's scheduled pass.

    Returns:
        A dict with one of the following shapes:
        - ``{"status": "disabled"}`` – retention is turned off and force is False.
        - ``{"status": "not_scheduled_now"}`` – current hour does not match the
          configured run_time hour and force is False.
        - ``{"status": "already_ran_today"}`` – the task already completed
          successfully today in the configured timezone and force is False.
        - ``{"status": "completed", "deleted": int, "failed": int}`` – the
          deletion pass finished; deleted/failed counts reflect file outcomes.

    Raises:
        Exception: Any unexpected error propagates so Celery records the task as
            FAILURE. It used to be swallowed into ``{"status": "error"}``, which
            Celery records as SUCCESS — a permanently broken retention job then
            looked healthy on every one of its hourly runs.
    """
    from app.services.system.system_settings_service import get_retention_config
    from app.services.system.system_settings_service import set_setting

    try:
        # Phase 1 — read (short session, Postgres only). Everything that leaves
        # is plain data: the deletions below are MinIO + OpenSearch round trips
        # and must not run with this session open.
        with session_scope() as db:
            config = get_retention_config(db)

            if not force:
                # Guard 1: retention must be enabled
                if not config["retention_enabled"]:
                    logger.debug("cleanup_expired_files: retention disabled, skipping")
                    return {"status": "disabled"}

                # Guard 2: current hour must match the scheduled run hour
                tz = ZoneInfo(config["timezone"])
                now_local = datetime.now(tz)
                scheduled_hour = _scheduled_retention_hour(config["run_time"])
                if now_local.hour != scheduled_hour:
                    logger.debug(
                        f"cleanup_expired_files: not scheduled hour "
                        f"(now={now_local.hour}, scheduled={scheduled_hour}), skipping"
                    )
                    return {"status": "not_scheduled_now"}

                # Guard 3: must not have already run today in this timezone
                last_run_str = config["last_run"]
                if last_run_str is not None:
                    try:
                        last_run_utc = datetime.fromisoformat(last_run_str)
                        last_run_local = last_run_utc.astimezone(tz)
                        if last_run_local.date() == now_local.date():
                            logger.debug("cleanup_expired_files: already ran today, skipping")
                            return {"status": "already_ran_today"}
                    except (ValueError, TypeError) as parse_err:
                        logger.warning(
                            f"cleanup_expired_files: could not parse last_run "
                            f"'{last_run_str}': {parse_err}; proceeding with run"
                        )

            global_retention_days = config["retention_days"]
            # Build the age cutoff in UTC
            cutoff = datetime.now(UTC) - timedelta(days=global_retention_days)

            # Cloud-edition seam: a per-org retention OVERRIDE may keep files
            # longer (premium tier) or shorter (free tier) than the global
            # window. The candidate query must include every file that ANY
            # effective retention could expire, i.e. everything older than the
            # SHORTEST retention in effect; the per-file check below then
            # applies each file's own effective retention (longer-retention
            # tenants' files are simply kept). Community: no resolver -> min is
            # None -> unchanged global window.
            from app.services.organizations.tenant_limits import min_retention_override_days
            from app.services.organizations.tenant_limits import resolve_retention_days

            min_override = min_retention_override_days()
            query_days = (
                min(global_retention_days, min_override)
                if min_override is not None
                else global_retention_days
            )
            query_cutoff = datetime.now(UTC) - timedelta(days=query_days)

            expired = _select_expired_files(
                db, config, cutoff, query_cutoff, resolve_retention_days
            )

        logger.info(
            f"cleanup_expired_files: {len(expired)} file(s) past their effective retention "
            f"(query_cutoff={query_cutoff.isoformat()}, global_days={global_retention_days})"
        )

        # Phase 2 — delete. One SHORT session PER FILE, so a pass over hundreds
        # of files no longer holds a single transaction across hundreds of MinIO
        # and OpenSearch round trips.
        deleted, failed = _purge_expired_files(expired)

        # Phase 3 — write (short session, Postgres only).
        # Persist run metadata to system settings — store with explicit UTC offset
        # so the already_ran_today guard parses correctly on any server timezone.
        # A FORCED run deliberately does not claim the day: retention_last_run is
        # the already-ran-today guard's input, so stamping it from a manual run
        # suppressed that day's scheduled pass, which is the one that respects the
        # configured window.
        with session_scope() as db:
            if not force:
                run_timestamp = datetime.now(UTC).isoformat()
                set_setting(
                    db,
                    "files.retention_last_run",
                    run_timestamp,
                    "ISO UTC timestamp of the last retention cleanup run",
                )
            set_setting(
                db,
                "files.retention_last_run_deleted",
                deleted,
                "Number of files deleted in the most recent retention cleanup run",
            )

        logger.info(f"cleanup_expired_files: completed — deleted={deleted}, failed={failed}")
        return {"status": "completed", "deleted": deleted, "failed": failed}

    except Exception as exc:
        # Re-raise: an hourly task that deletes user media must report a failure AS a
        # failure. Returning an error dict made Celery record SUCCESS, so a retention
        # job broken by a bad setting or an unreachable MinIO was invisible.
        logger.error(f"cleanup_expired_files: unexpected error: {exc}", exc_info=True)
        raise
