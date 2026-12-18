"""Bulk ``retry`` and ``reprocess``: the two actions that reset a file and re-dispatch it.

They mirror the single-file ``/retry`` (``management``) and ``/reprocess`` (``reprocess``)
routes gate for gate -- status, retry ceiling, media availability -- and report a refusal as
that file's ``BulkActionResult`` instead of aborting the batch. The legal-hold gate runs before
either, in ``bulk_actions`` (``bulk_action_handlers.bulk_hold_refusal``), for every verb that
changes a file.
"""

from sqlalchemy.orm import Session

from app.api.endpoints.files.bulk_action_handlers import BulkActionResult
from app.api.endpoints.files.media_less_guard import media_less_refusal
from app.core.env import env_bool
from app.core.pipeline_stages import MEDIA_REQUIRING_STAGES
from app.core.pipeline_stages import ReprocessStage
from app.models.media import FileStatus
from app.services.files.file_route_queries import get_file_by_id
from app.services.jobs.file_retry import reset_file_for_retry
from app.services.jobs.file_retry import transcript_is_regenerable
from app.services.system import system_settings_service
from app.tasks.transcription import dispatch_transcription_pipeline


def _handle_retry_action(
    db: Session, file_uuid: str, file_id: int, reset_retry_count: bool, is_admin: bool
) -> BulkActionResult:
    """Handle retry action for bulk operations.

    Mirrors the single-file `POST /{file_uuid}/retry` in `management`: same status gate (a bulk
    "retry" on a COMPLETED file used to sail through and `reset_file_for_retry` would
    delete its transcript segments), same admin-only `reset_retry_count`, and the same
    ceiling check via `retry_ceiling_message`. This handler used to skip all three, so
    the ceiling stayed fully bypassable through the gallery's bulk-retry button even
    after the single-file route was hardened (issue #545-adjacent — a fix landed on
    fewer than every route reachable for the same action).
    """

    db_file = get_file_by_id(db, file_id)
    if not db_file:
        return BulkActionResult(
            file_uuid=file_uuid,
            success=False,
            message="File not found",
            error="NOT_FOUND",
        )

    if db_file.status not in [FileStatus.ERROR, FileStatus.CANCELLED, FileStatus.ORPHANED]:
        return BulkActionResult(
            file_uuid=file_uuid,
            success=False,
            message=f"File cannot be retried in current status: {db_file.status}",
            error="INVALID_STATUS",
        )

    if reset_retry_count and not is_admin:
        return BulkActionResult(
            file_uuid=file_uuid,
            success=False,
            message="Only an admin may reset the retry count.",
            error="FORBIDDEN",
        )

    if not reset_retry_count and not is_admin:
        ceiling_message = system_settings_service.retry_ceiling_message(
            db, int(db_file.retry_count or 0)
        )
        if ceiling_message:
            return BulkActionResult(
                file_uuid=file_uuid,
                success=False,
                message=ceiling_message,
                error="RETRY_CEILING_REACHED",
            )

    success = reset_file_for_retry(db, file_id, reset_retry_count)
    if not success:
        return BulkActionResult(
            file_uuid=file_uuid,
            success=False,
            message="Failed to reset file for retry",
            error="RESET_FAILED",
        )

    if not env_bool("SKIP_CELERY"):
        task_id = dispatch_transcription_pipeline(file_uuid=file_uuid, reuse_requested_options=True)
        message = f"Retry started (task: {task_id})"
    else:
        message = "Retry prepared (test mode)"

    return BulkActionResult(file_uuid=file_uuid, success=True, message=message)


def _handle_reprocess_action(
    db: Session,
    file_uuid: str,
    file_id: int,
    is_admin: bool,
    stages: list[ReprocessStage] | None = None,
    disable_diarization: bool = False,
    *,
    user_id: int | None,
) -> BulkActionResult:
    """Handle reprocess action for bulk operations.

    Ceiling check + `reset_retry_count` mirror the single-file
    `files/reprocess.py::reprocess_file` exactly: a non-admin is blocked once the
    ceiling is reached (`retry_ceiling_message`), and `reset_file_for_retry` is always
    called with `reset_retry_count=False` — reprocessing increments the counter like a
    normal attempt, it never zeroes it, admin or not. This handler used to hardcode
    `True` for every caller, which zeroed the counter unconditionally and defeated the
    ceiling on every future retry of the file too, including through the routes that
    do enforce it.
    """

    db_file = get_file_by_id(db, file_id)
    if not db_file:
        return BulkActionResult(
            file_uuid=file_uuid,
            success=False,
            message="File not found",
            error="NOT_FOUND",
        )

    # Only reprocess completed or error files
    if db_file.status not in [FileStatus.COMPLETED, FileStatus.ERROR, FileStatus.CANCELLED]:
        return BulkActionResult(
            file_uuid=file_uuid,
            success=False,
            message=f"Cannot reprocess file in {db_file.status} status",
            error="INVALID_STATUS",
        )

    if not is_admin:
        ceiling_message = system_settings_service.retry_ceiling_message(
            db, int(db_file.retry_count or 0)
        )
        if ceiling_message:
            return BulkActionResult(
                file_uuid=file_uuid,
                success=False,
                message=ceiling_message,
                error="RETRY_CEILING_REACHED",
            )

    # An imported transcript has no recording to re-run (the single-file route says the same).
    if (refusal := media_less_refusal(db_file, stages)) is not None:
        return BulkActionResult(
            file_uuid=file_uuid, success=False, message=refusal, error="NO_MEDIA"
        )

    # Issue #872: this is the bulk gallery action, so one click can reach many
    # files. Mirror the single-file endpoint's refusal — `reset_file_for_retry`
    # guards its own deletes, but `clear_selective_data` below runs even when
    # `transcription` is not among the stages (`rediarize` deletes speakers).
    needs_media = not stages or bool(MEDIA_REQUIRING_STAGES.intersection(stages))
    if needs_media and not transcript_is_regenerable(db, db_file):
        return BulkActionResult(
            file_uuid=file_uuid,
            success=False,
            message=(
                "This file's media could not be found in storage, so reprocessing "
                "would delete its existing transcript with nothing to regenerate it from."
            ),
            error="MEDIA_UNAVAILABLE",
        )

    # The single-file endpoint's pipeline-plan refusal (#1228), before anything is cleared:
    # the same decision, reported per file with the plan's fixed sentence.
    from app.api.endpoints.files.reprocess import unrunnable_rerun_code
    from app.services.transcription.pipeline_plan import ISSUE_MESSAGES

    refused_code = unrunnable_rerun_code(
        db,
        int(db_file.user_id),
        stages,
        whisper_model=None,
        disable_diarization=disable_diarization,
    )
    if refused_code is not None:
        return BulkActionResult(
            file_uuid=file_uuid,
            success=False,
            message=ISSUE_MESSAGES[refused_code],
            error=refused_code,
        )

    if stages:
        # Selective reprocessing
        from app.api.endpoints.files.reprocess_clear import clear_selective_data
        from app.api.endpoints.files.reprocess_dispatch import dispatch_selective_tasks

        if "transcription" in stages:
            success = reset_file_for_retry(db, file_id, False)
            if not success:
                return BulkActionResult(
                    file_uuid=file_uuid,
                    success=False,
                    message="Failed to reset file for reprocessing",
                    error="RESET_FAILED",
                )

        clear_selective_data(db, db_file, stages, user_id=user_id)
        dispatch_selective_tasks(
            file_uuid,
            stages,
            file_id=file_id,
            user_id=int(db_file.user_id),
            disable_diarization=disable_diarization,
            owner_id=int(db_file.user_id),
            db=db,
        )
        message = f"Selective reprocessing started (stages: {', '.join(stages)})"
        return BulkActionResult(file_uuid=file_uuid, success=True, message=message)

    # Full reprocess (backward compatible)
    success = reset_file_for_retry(db, file_id, False)
    if not success:
        return BulkActionResult(
            file_uuid=file_uuid,
            success=False,
            message="Failed to reset file for reprocessing",
            error="RESET_FAILED",
        )

    if not env_bool("SKIP_CELERY"):
        task_id = dispatch_transcription_pipeline(
            file_uuid=file_uuid,
            # False must reach the pipeline as "not asked" (see start_reprocessing_task).
            disable_diarization=True if disable_diarization else None,
        )
        message = f"Reprocessing started (task: {task_id})"
    else:
        message = "Reprocessing prepared (test mode)"

    return BulkActionResult(file_uuid=file_uuid, success=True, message=message)
