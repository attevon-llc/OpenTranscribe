"""Delete-safety checks and the retry reset for a media file."""

import logging
import time

import urllib3
from minio.error import MinioException
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.enums import FileStatus
from app.core.env import env_bool
from app.core.media_origin import has_media
from app.db.session_utils import get_refreshed_object
from app.models.media import MediaFile
from app.services.files.file_status import set_media_file_status
from app.services.jobs import file_job_queries
from app.services.jobs.task_cancel import cancel_active_task
from app.services.transcripts.transcript_segment_queries import file_has_transcript

logger = logging.getLogger(__name__)


#: SQLSTATE 40P01 (deadlock_detected) — the standard Postgres code, checked instead of a
#: driver-specific exception class so this survives a DB-driver swap. A deadlock is a
#: transient, order-of-execution artifact (Postgres picks a victim transaction to abort so
#: the others can proceed) — retrying it is the correct response, not a workaround.
_DEADLOCK_SQLSTATE = "40P01"


_DEADLOCK_RETRY_ATTEMPTS = 3


_DEADLOCK_RETRY_DELAY_S = 0.5


def media_object_is_resolvable(media_file: MediaFile) -> bool:
    """Whether this row's media actually resolves to an object in storage.

    Fails **closed**: only a positive "the object is there" answers True. The
    caller uses this to decide whether deleting a transcript is recoverable, and
    the two error directions are not symmetric — reading a storage outage as
    "present" destroys the transcript, reading it as "absent" merely refuses a
    reprocess the user can repeat once storage is back.

    Args:
        media_file: The file whose ``storage_path`` should be resolved.

    Returns:
        True only when the object was confirmed present.
    """
    if not has_media(media_file.source_kind):
        # An imported transcript: its storage_path is a sentinel naming no object.
        return False

    storage_path = media_file.storage_path
    if not storage_path:
        # The repo's own "this row has no media" convention (four writers, eight
        # readers) — there is nothing to look up.
        return False

    if env_bool("SKIP_S3"):
        # No object storage is in play in this deployment mode, so there is no
        # absence to confirm and nothing this check could learn. Same switch the
        # upload/streaming/thumbnail paths already read.
        return True

    from app.services.storage.objects import object_exists_and_size

    try:
        return object_exists_and_size(str(storage_path)) is not None
    except (MinioException, urllib3.exceptions.HTTPError, OSError) as e:
        # object_exists_and_size only returns None for a genuine "no such key";
        # everything else (outage, credentials, network) raises, and none of
        # those is evidence the object is gone.
        logger.warning(
            f"Could not confirm media object {storage_path!r} for file {media_file.id}: "
            f"{type(e).__name__}: {e}. Treating it as unresolvable.",
            exc_info=True,
        )
        return False


def transcript_is_regenerable(db: Session, media_file: MediaFile) -> bool:
    """Whether re-running the pipeline could reproduce this file's transcript.

    False only when the file **has** transcript segments and its media object
    cannot be found — the state in which clearing the transcript destroys the
    only copy (issue #872). A file with no segments has nothing to lose, so it
    stays retryable: rows created by the upload, URL-ingestion, media-download
    and watch-source paths legitimately carry no storage object yet, and
    retrying one is how the download re-runs.

    Args:
        db: Database session.
        media_file: The file about to have its transcript cleared.

    Returns:
        True when clearing the transcript is safe.
    """
    has_segments = file_has_transcript(db, int(media_file.id))
    if not has_segments:
        return True

    return media_object_is_resolvable(media_file)


def reset_file_for_retry(db: Session, file_id: int, reset_retry_count: bool = False) -> bool:
    """Reset a file for retry processing.

    Args:
        db: Database session
        file_id: ID of the file to reset
        reset_retry_count: Whether to reset the retry count to 0

    Returns:
        True if reset was successful, False otherwise
    """
    for attempt in range(1, _DEADLOCK_RETRY_ATTEMPTS + 1):
        outcome = _reset_once(db, file_id, reset_retry_count, attempt)
        if outcome is not None:
            return outcome
    return False


def _reset_once(db: Session, file_id: int, reset_retry_count: bool, attempt: int) -> bool | None:
    """One attempt of :func:`reset_file_for_retry`: its result, or None after a deadlock to retry."""
    media_file = get_refreshed_object(db, MediaFile, file_id)
    if not media_file:
        return False

    # Issue #1276: a held file's transcript is evidence. The entry points answer 409 first;
    # this is the backstop for any caller that did not, so none can replace a held transcript.
    from app.services.holds.hold_guard import hold_state

    if hold_state(db, file_id).held:
        logger.error(f"Refusing to reset file {file_id} for retry: it is under a legal hold.")
        return False
    # D-046: a quarantined file's transcript is what the takedown is about, and a trashed
    # file is left as it was until its restore (owner ruling 2026-12-21). The entry points
    # answer 409 or 404 first; this backstop keeps any caller that did not from deleting it.
    from app.services.files.file_availability import is_unavailable

    if is_unavailable(media_file):
        logger.error(
            f"Refusing to reset file {file_id} for retry: it is under takedown or in the trash."
        )
        return False

    # Issue #872: the deletes below are unconditional and COMMIT, so a file
    # whose media cannot be found loses its only copy of the transcript with
    # nothing left to regenerate it from. The refusal lives here rather than
    # at the callers because every reprocess/retry/recovery entry point
    # reaches this one function.
    if not transcript_is_regenerable(db, media_file):
        logger.error(
            f"Refusing to reset file {file_id} for retry: it has transcript segments "
            f"and its media object ({media_file.storage_path!r}) could not be resolved "
            "in storage, so re-running the pipeline could not reproduce them."
        )
        return False

    try:
        # Cancel any active task first
        if media_file.active_task_id:
            cancel_active_task(db, file_id)

        # Reset retry count if requested. `retry_count` is nullable with a Python-side
        # default of 0, so a NULL row must be normalized rather than incremented in
        # place — this is the manual-retry entry point (POST /my-files/{uuid}/retry),
        # and a bare `+= 1` here turns a NULL row into a 500 the user cannot get past.
        if reset_retry_count:
            media_file.retry_count = 0
        else:
            media_file.retry_count = int(media_file.retry_count or 0) + 1

        # Reset file state
        set_media_file_status(media_file, FileStatus.PENDING)
        media_file.active_task_id = None
        media_file.task_started_at = None
        media_file.task_last_update = None
        media_file.cancellation_requested = False
        media_file.last_error_message = None
        # A retry that clears the message but keeps the retry-policy classification
        # would strand a `worker_lost` category on a freshly-PENDING row.
        media_file.error_category = None
        media_file.force_delete_eligible = False

        # Clear existing transcript data for clean retry
        # The user's corrections of the speakers deleted below are kept by the audio
        # they judged, read while the segments still name them (issue #1233).
        from app.services.speakers.speaker_correction_carryover import stash_file_corrections

        stash_file_corrections(db, int(file_id))

        # Delete existing transcript segments
        file_job_queries.delete_transcript_segments(db, file_id)

        # Delete existing speakers. What they belonged to is read first: the
        # CASCADE forgets which clusters and profiles averaged their voices in,
        # and their voiceprints were never removed here at all (issue #1214).
        from app.services.speakers.speaker_cleanup import capture_speaker_impact

        speaker_impact = capture_speaker_impact(
            db,
            file_job_queries.speaker_ids_of_file(db, file_id),
            removed=True,
            reindex=False,
        )
        file_job_queries.delete_speakers(db, file_id)

        # Delete existing analytics
        file_job_queries.delete_analytics(db, file_id)

        # Clear related task records for clean slate
        file_job_queries.delete_task_rows(db, file_id)

        # Reset summary fields so auto-summary triggers correctly after transcription retry
        media_file.summary_data = None
        media_file.summary_opensearch_id = None
        media_file.summary_status = "pending"

        db.commit()

        # A residual is logged at ERROR by the shared cleanup; the retry proceeds.
        from app.services.speakers.speaker_cleanup import reconcile_speaker_impact

        reconcile_speaker_impact(db, speaker_impact)

        # Prune the OpenSearch summary plane to match the cleared column
        # (issue #963) — a transcription retry may never reach a fresh
        # summary generation, so nothing else is guaranteed to.
        from app.tasks.search.search_file_field_tasks import index_file_summary

        index_file_summary.delay(int(file_id))

        logger.info(f"Reset file {file_id} for retry (attempt {media_file.retry_count})")
        return True

    except OperationalError as e:
        db.rollback()
        is_deadlock = getattr(getattr(e, "orig", None), "pgcode", None) == _DEADLOCK_SQLSTATE
        if is_deadlock and attempt < _DEADLOCK_RETRY_ATTEMPTS:
            logger.warning(
                f"Deadlock resetting file {file_id} for retry "
                f"(attempt {attempt}/{_DEADLOCK_RETRY_ATTEMPTS}); retrying"
            )
            time.sleep(_DEADLOCK_RETRY_DELAY_S)
            return None
        logger.error(f"Failed to reset file {file_id} for retry: {e}", exc_info=True)
        return False

    except Exception:  # boundary: the caller reads False as "reset failed"
        logger.exception(f"Failed to reset file {file_id} for retry")
        db.rollback()
        return False
