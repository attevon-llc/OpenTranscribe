"""Celery task that computes and stores the analytics of a transcript."""

import logging
from typing import Any

from app.core.celery import celery_app
from app.core.enums import PostProcessingTask
from app.core.queues import CPUPriority
from app.core.task_policy import OneShotTask
from app.db.session_utils import session_scope
from app.services.files.analytics_service import AnalyticsService
from app.services.files.post_processing_status import tracks_post_processing

# Setup logging
logger = logging.getLogger(__name__)


@celery_app.task(
    bind=True,
    name="analytics.analyze_transcript",
    base=OneShotTask,
    priority=CPUPriority.USER_TRIGGERED,
)
@tracks_post_processing(PostProcessingTask.ANALYTICS, file_param="file_uuid")
def analyze_transcript_task(self: Any, file_uuid: str) -> dict[str, Any]:
    """Analyze a transcript to extract comprehensive analytics.

    Covers:
    - Speaker talk time and statistics
    - Turn-taking analysis
    - Interruption detection
    - Question analysis
    - Overall metrics

    Args:
        self: The bound Celery task instance.
        file_uuid: UUID of the MediaFile to analyze
    """
    from app.services.access.uuid_helpers import get_file_by_uuid

    task_id = self.request.id
    file_id = None

    with session_scope() as db:
        try:
            # Get media file from database
            media_file = get_file_by_uuid(db, file_uuid)
            if not media_file:
                raise ValueError(f"Media file with UUID {file_uuid} not found")

            file_id = int(media_file.id)  # Get internal ID for database operations

            # Create task record
            from app.services.jobs.task_status import create_task_record
            from app.services.jobs.task_status import update_task_status

            create_task_record(db, task_id, int(media_file.user_id), file_id, "analytics")

            # Update task status
            update_task_status(db, task_id, "in_progress", progress=0.1)

            # Compute comprehensive analytics using the new service
            success = AnalyticsService.compute_and_save_analytics(db, file_id)

            if not success:
                raise ValueError(f"Failed to compute analytics for file {file_id}")

            # Update task progress - analytics computation complete
            update_task_status(db, task_id, "in_progress", progress=0.6)

            # Analytics computation complete - update final progress

            # Update task as completed
            update_task_status(db, task_id, "completed", progress=1.0, completed=True)

            logger.info(
                f"Successfully analyzed file {media_file.filename} with comprehensive analytics"
            )

            return {"status": "success", "file_id": file_id}

        except Exception as e:
            # Handle errors
            logger.exception(f"Error analyzing file {file_id}: {e!s}")
            from app.services.jobs.task_status import update_task_status

            update_task_status(db, task_id, "failed", error_message=str(e), completed=True)
            return {"status": "error", "message": str(e)}
