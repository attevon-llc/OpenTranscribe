"""Error-state and stalled-download detection (mixin of ``TaskDetectionService``).

Split out of ``task_detection_service``.
"""

import logging
import time
from datetime import UTC
from datetime import datetime
from datetime import timedelta

from sqlalchemy.orm import Session

from app.core.task_config import TaskRecoveryConfig
from app.core.tenancy import UNSCOPED
from app.core.tenancy import OrgScope
from app.models.media import FileStatus
from app.models.media import MediaFile
from app.models.media import exclude_open_live_files
from app.utils.db_helpers import owned_in_tenant
from app.utils.error_classification import ErrorCategory

logger = logging.getLogger(__name__)


class TaskDetectionErrorsMixin:
    """Detection of files in an error or download-stalled state."""

    config: TaskRecoveryConfig

    def identify_stuck_downloading_files(self, db: Session) -> list[MediaFile]:
        """Files in DOWNLOADING whose download no longer runs.

        A URL download holds a lease (``task_liveness.download_run_id``) for as long as it runs,
        refreshed by a daemon thread and handed back to the queue across a Celery retry. A file
        is stuck when that lease reads DEAD: no worker holds it and no retry is waiting. A
        RUNNING or QUEUED lease is alive however long the download takes, and an unreadable
        Redis (UNKNOWN) concludes nothing.

        This used to judge age from ``upload_time`` (the file's creation) and look for Task rows
        of a download type that nothing writes, so every download still running five minutes
        after its file was created was reset and downloaded a second time.

        Args:
            db: Database session

        Returns:
            List of files stuck in downloading
        """
        from app.core.task_liveness import RunState
        from app.core.task_liveness import download_run_id
        from app.core.task_liveness import probe_runs

        downloading_files = (
            db.query(MediaFile).filter(MediaFile.status == FileStatus.DOWNLOADING).all()
        )
        if not downloading_files:
            return []

        leases = probe_runs(download_run_id(str(mf.uuid)) for mf in downloading_files)
        stuck_files = [
            mf
            for mf in downloading_files
            if leases[download_run_id(str(mf.uuid))].state == RunState.DEAD
        ]
        if stuck_files:
            logger.info(f"Identified {len(stuck_files)} files stuck in DOWNLOADING status")
        return stuck_files

    def identify_stranded_playlist_dispatches(self, db: Session) -> list[MediaFile]:
        """Playlist placeholders whose claimed download was never started (issue #1159).

        ``media_playlist_processing`` commits a download's claim before it sends the message,
        so a worker lost between the two leaves a QUEUED placeholder that nothing will
        download. A claim is stranded once it is ``PLAYLIST_DISPATCH_GRACE_SECONDS`` past the
        time it was due (its countdown is in that time) and no delivery has started it. There
        is no Task row for a download to check; a merely late message is safe because the
        re-send carries the same task id and the download task starts only one of them.

        A delivery lost after it started the claim (``DOWNLOAD_STARTED_KEY``, the epoch second
        it did) and before the file reached DOWNLOADING leaves the same QUEUED placeholder, its
        message already acked. It is stranded once it started a grace ago as well and its
        download lease (``task_liveness.download_run_id``) reads DEAD; a RUNNING or QUEUED
        lease, or an unreadable Redis (UNKNOWN), leaves it alone. Its re-send carries a NEW task
        id, since the download task turns away a second start under the old one.
        """
        from sqlalchemy import BigInteger
        from sqlalchemy import case
        from sqlalchemy import func
        from sqlalchemy import or_

        from app.core.task_liveness import RunState
        from app.core.task_liveness import download_run_id
        from app.core.task_liveness import probe_runs
        from app.services.media_sources.media_download_playlist import DOWNLOAD_DUE_AT_KEY
        from app.services.media_sources.media_download_playlist import DOWNLOAD_STARTED_KEY
        from app.services.media_sources.media_download_playlist import DOWNLOAD_TASK_ID_KEY

        cutoff = int(time.time()) - self.config.PLAYLIST_DISPATCH_GRACE_SECONDS
        due_at = MediaFile.metadata_raw[DOWNLOAD_DUE_AT_KEY].astext.cast(BigInteger)
        started = MediaFile.metadata_raw[DOWNLOAD_STARTED_KEY]
        # A start stamped before it carried its time (JSON ``true``) reads as long ago.
        started_at = case(
            (func.jsonb_typeof(started) == "number", started.astext.cast(BigInteger)), else_=0
        )
        claims = (
            db.query(MediaFile)
            .filter(
                MediaFile.status == FileStatus.QUEUED,
                or_(MediaFile.storage_path.is_(None), MediaFile.storage_path == ""),
                MediaFile.metadata_raw.has_key(DOWNLOAD_TASK_ID_KEY),
                due_at < cutoff,
                or_(~MediaFile.metadata_raw.has_key(DOWNLOAD_STARTED_KEY), started_at < cutoff),
            )
            .all()
        )
        started_claims = [mf for mf in claims if DOWNLOAD_STARTED_KEY in (mf.metadata_raw or {})]
        leases = probe_runs(download_run_id(str(mf.uuid)) for mf in started_claims)
        return [
            mf
            for mf in claims
            if DOWNLOAD_STARTED_KEY not in (mf.metadata_raw or {})
            or leases[download_run_id(str(mf.uuid))].state == RunState.DEAD
        ]

    def identify_oom_error_files(self, db: Session) -> list[MediaFile]:
        """
        Identify ERROR files with OOM errors that are eligible for retry.

        A file is eligible if:
        1. Status is ERROR
        2. The failure site stored the GPU-OOM retry category (``error_category ==
           "gpu_oom"``). Keyed off the stored code, not ``last_error_message`` — that
           column holds a fixed user-facing sentence, not the raw CUDA text (issue #959).
        3. Sufficient time has passed since last_recovery_attempt (exponential backoff)

        Args:
            db: Database session

        Returns:
            List of files eligible for OOM retry
        """
        now = datetime.now(UTC)

        # Query ERROR files the failure site classified as GPU OOM
        oom_files = (
            db.query(MediaFile)
            .filter(
                MediaFile.status == FileStatus.ERROR,
                MediaFile.error_category == ErrorCategory.GPU_OOM.value,
            )
            .all()
        )

        eligible_files = []
        for media_file in oom_files:
            # Calculate exponential backoff delay: 2^retry_count * 10 minutes.
            # `retry_count` is a nullable Integer whose 0 is a *default*, not a NOT NULL
            # constraint, so a row can legitimately hold NULL. Every other read of it in
            # this module and in task_recovery_service normalizes with `or 0`; this one
            # did not, and `2 ** None` raises TypeError. That exception is uncaught in
            # `periodic_health_check` step 4, so a single NULL row aborted the whole pass
            # and silently disabled steps 5-7 (retriable errors, stuck LLM tasks,
            # false-positive resets, post-transcription recovery) on every cycle.
            retry_count = int(media_file.retry_count or 0)
            backoff_minutes = (2**retry_count) * self.config.OOM_BACKOFF_BASE_MINUTES
            backoff_delay = timedelta(minutes=backoff_minutes)

            # Check if enough time has passed since last recovery attempt
            if media_file.last_recovery_attempt:
                time_since_last_attempt = now - media_file.last_recovery_attempt
                if time_since_last_attempt < backoff_delay:
                    logger.debug(
                        f"Skipping OOM retry for file {media_file.id} - "
                        f"backoff not elapsed ({time_since_last_attempt} < {backoff_delay})"
                    )
                    continue

            eligible_files.append(media_file)

        if eligible_files:
            logger.info(f"Identified {len(eligible_files)} files eligible for OOM retry")

        return eligible_files

    def identify_retriable_error_files_split(
        self,
        db: Session,
        youtube_batch_size: int = 3,
        transcription_batch_size: int = 20,
    ) -> tuple[list[MediaFile], list[MediaFile]]:
        """Split retriable errors into YouTube downloads vs transcription retries.

        YouTube downloads (source_url set, no storage_path) are throttled to a
        small batch to respect YouTube rate limits.  Transcription retries are
        less sensitive and use a larger batch.

        Returns:
            Tuple of (youtube_files, transcription_files).
        """
        from app.utils.error_classification import ErrorCategory
        from app.utils.error_classification import get_retry_delay
        from app.utils.error_classification import should_retry

        now = datetime.now(UTC)

        retriable_categories = [
            ErrorCategory.AUTH_OR_RATE_LIMIT.value,
            ErrorCategory.NETWORK_ERROR.value,
            ErrorCategory.TEMPORARY_SERVICE_ERROR.value,
            ErrorCategory.SYSTEM_ERROR.value,
            ErrorCategory.WORKER_LOST.value,
            ErrorCategory.DUPLICATE_KEY.value,
            ErrorCategory.UNKNOWN.value,
        ]

        error_files = (
            db.query(MediaFile)
            .filter(
                MediaFile.status == FileStatus.ERROR,
                MediaFile.error_category.in_(retriable_categories),
            )
            .order_by(MediaFile.completed_at.asc())
            .all()
        )

        youtube_files: list[MediaFile] = []
        transcription_files: list[MediaFile] = []

        for media_file in error_files:
            error_category = ErrorCategory(media_file.error_category)
            if not should_retry(error_category, int(media_file.retry_count or 0)):
                continue

            if media_file.completed_at:
                time_since_failure = (now - media_file.completed_at).total_seconds()
                required_delay = get_retry_delay(error_category, int(media_file.retry_count or 0))
                if time_since_failure < required_delay:
                    continue

            # YouTube download: has source_url but no storage_path (or empty)
            is_youtube = bool(media_file.source_url) and not media_file.storage_path

            if is_youtube:
                if len(youtube_files) < youtube_batch_size:
                    youtube_files.append(media_file)
            else:
                if len(transcription_files) < transcription_batch_size:
                    transcription_files.append(media_file)

            # Stop early if both batches full
            if (
                len(youtube_files) >= youtube_batch_size
                and len(transcription_files) >= transcription_batch_size
            ):
                break

        if youtube_files or transcription_files:
            logger.info(
                f"Retriable split: {len(youtube_files)} YouTube "
                f"(limit {youtube_batch_size}), "
                f"{len(transcription_files)} transcription "
                f"(limit {transcription_batch_size})"
            )

        return youtube_files, transcription_files

    def find_user_problem_files(
        self,
        db: Session,
        user_id: int | None = None,
        *,
        organization_id: OrgScope = UNSCOPED,
    ) -> list[MediaFile]:
        """
        Find files that may need recovery for a specific user or all users.

        Args:
            db: Database session
            user_id: Optional user ID to filter by
            organization_id: With ``user_id``, restrict to that user's files in this
                tenant (an org id, or None for org-less files). UNSCOPED (default)
                applies no tenant gate — the admin sweep.

        Returns:
            List of files that may need recovery
        """
        query = db.query(MediaFile)
        if user_id:
            query = query.filter(
                owned_in_tenant(MediaFile, user_id=user_id, organization_id=organization_id)
            )

        problem_files = query.filter(
            MediaFile.status.in_([FileStatus.PROCESSING, FileStatus.PENDING]),
            # A live recording belongs to the live sweeper until its session has ended.
            exclude_open_live_files(),
        ).all()

        # Filter by age
        aged_files = []
        age_threshold = timedelta(hours=self.config.FILE_RECOVERY_AGE_THRESHOLD)

        for media_file in problem_files:
            # `server_default=now()` is NOT a NOT NULL constraint — the premise this
            # assert rested on is the one the retry_count bug disproved (issue #431).
            # The query above filters only on status and user_id, and this loop has no
            # try/except, so a single NULL upload_time aborted the whole sweep with an
            # AssertionError (and vanished entirely under `python -O`). A row with no
            # upload time cannot be aged, so it is not yet old enough to recover.
            if media_file.upload_time is None:
                logger.warning("File %s has no upload_time; skipping age check", media_file.id)
                continue
            file_age = datetime.now(UTC) - media_file.upload_time
            if file_age > age_threshold:
                aged_files.append(media_file)

        logger.info(f"Found {len(aged_files)} problem files for user {user_id or 'all'}")
        return aged_files

    def identify_stuck_pending_download_files(self, db: Session) -> list[MediaFile]:
        """
        Identify PENDING files that have download errors and should be marked ERROR.

        These are files stuck in PENDING status with download failure messages
        (e.g., "requires sign-in", "private video", "not available") that will
        never succeed on retry.

        Args:
            db: Database session

        Returns:
            List of PENDING files that should be marked as ERROR
        """
        from sqlalchemy import or_

        # Files stuck in PENDING for > 1 hour with download error messages
        stale_time = datetime.now(UTC) - timedelta(hours=1)

        stuck_pending = (
            db.query(MediaFile)
            .filter(
                MediaFile.status == FileStatus.PENDING,
                MediaFile.upload_time < stale_time,
                MediaFile.file_size == 0,
                or_(MediaFile.storage_path.is_(None), MediaFile.storage_path == ""),
                MediaFile.last_error_message.isnot(None),
            )
            .all()
        )

        # Filter for known unrecoverable error patterns
        unrecoverable_patterns = [
            "sign-in",
            "private video",
            "not available",
            "members-only",
            "removed",
            "deleted",
        ]

        stuck_files = []
        for media_file in stuck_pending:
            if media_file.last_error_message:
                error_lower = media_file.last_error_message.lower()
                if any(pattern in error_lower for pattern in unrecoverable_patterns):
                    stuck_files.append(media_file)

        if stuck_files:
            logger.info(
                f"Identified {len(stuck_files)} PENDING files with unrecoverable download errors"
            )

        return stuck_files
