"""Starting one downstream pipeline stage on its own, by stage name.

Used by a reprocess request, by a re-diarize that finishes, and by the post-transcription
chain. Each stage's task is sent by its registered name (``Celery.send_task``), so this
module imports no task module: ``tasks`` imports ``services``, never the reverse.
"""

import logging
from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from app.core.celery import celery_app
from app.core.env import env_bool
from app.core.pipeline_stages import ReprocessStage
from app.core.queues import CPUPriority
from app.core.queues import EmbeddingPriority
from app.core.queues import NLPPriority
from app.db.session_utils import session_or_own

logger = logging.getLogger(__name__)

# Registered task names; ``Celery.send_task`` does not read a task's own ``priority``, so
# each send repeats the priority its decorator declares.
SEARCH_INDEXING_TASK = "index_transcript_search"
ANALYTICS_TASK = "analytics.analyze_transcript"
SPEAKER_LLM_TASK = "ai.identify_speakers"
SUMMARIZATION_TASK = "ai.generate_summary"
TOPIC_EXTRACTION_TASK = "ai.extract_topics"
SPEAKER_CLUSTERING_TASK = "speaker.cluster_for_file"


def _send(name: str, priority: int, **options: Any) -> None:
    celery_app.send_task(name, priority=priority, **options)


def _owner_ids(
    file_uuid: str, file_id: int | None, user_id: int | None, db: Session | None
) -> tuple[int, int]:
    """Internal file id and owner id, read from the DB only for the one that is missing."""
    if file_id is not None and user_id is not None:
        return file_id, user_id

    from app.services.access.uuid_helpers import get_file_by_uuid

    with session_or_own(db) as session:
        media_file = get_file_by_uuid(session, file_uuid)
        return (
            file_id if file_id is not None else int(media_file.id),
            user_id if user_id is not None else int(media_file.user_id),
        )


def _dispatch_search_indexing(
    file_uuid: str, file_id: int | None, user_id: int | None, db: Session | None
) -> None:
    file_id, user_id = _owner_ids(file_uuid, file_id, user_id, db)
    _send(
        SEARCH_INDEXING_TASK,
        EmbeddingPriority.PIPELINE_CRITICAL,
        kwargs={"file_id": file_id, "file_uuid": file_uuid, "user_id": user_id},
    )


def _dispatch_analytics(
    file_uuid: str, file_id: int | None, user_id: int | None, db: Session | None
) -> None:
    _send(ANALYTICS_TASK, CPUPriority.USER_TRIGGERED, kwargs={"file_uuid": file_uuid})


def _dispatch_speaker_llm(
    file_uuid: str, file_id: int | None, user_id: int | None, db: Session | None
) -> None:
    _send(SPEAKER_LLM_TASK, NLPPriority.USER_TRIGGERED, kwargs={"file_uuid": file_uuid})


def _dispatch_summarization(
    file_uuid: str, file_id: int | None, user_id: int | None, db: Session | None
) -> None:
    from app.models.media import MediaFile
    from app.services.access.uuid_helpers import get_by_uuid_optional
    from app.services.summaries.summary_template_resolution import template_for_redispatch

    # Reprocess has already cleared the summary; the provenance still names its template.
    with session_or_own(db) as session:
        media_file = get_by_uuid_optional(session, MediaFile, file_uuid)
        prompt_uuid = template_for_redispatch(session, media_file) if media_file else None
    _send(
        SUMMARIZATION_TASK,
        NLPPriority.USER_TRIGGERED,
        kwargs={"file_uuid": file_uuid, "prompt_uuid": prompt_uuid},
    )


def _dispatch_topic_extraction(
    file_uuid: str, file_id: int | None, user_id: int | None, db: Session | None
) -> None:
    _send(
        TOPIC_EXTRACTION_TASK,
        NLPPriority.AUTO_PIPELINE,
        kwargs={"file_uuid": file_uuid, "force_regenerate": True},
    )


def _dispatch_speaker_clustering(
    file_uuid: str, file_id: int | None, user_id: int | None, db: Session | None
) -> None:
    _, owner_id = _owner_ids(file_uuid, file_id, user_id, db)
    _send(SPEAKER_CLUSTERING_TASK, CPUPriority.PIPELINE_CRITICAL, args=[file_uuid, owner_id])


_StageDispatcher = Callable[[str, int | None, int | None, Session | None], None]

#: The task each downstream stage runs on its own. Every ``ReprocessStage`` is here or in
#: ``MEDIA_REQUIRING_STAGES`` (``transcription`` and ``rediarize`` start through
#: ``dispatch_selected_stages``); ``tests/unit/transcription/test_reprocess_stage_registry.py`` fails otherwise.
STAGE_DISPATCHERS: dict[ReprocessStage, _StageDispatcher] = {
    ReprocessStage.SEARCH_INDEXING: _dispatch_search_indexing,
    ReprocessStage.ANALYTICS: _dispatch_analytics,
    ReprocessStage.SPEAKER_LLM: _dispatch_speaker_llm,
    ReprocessStage.SUMMARIZATION: _dispatch_summarization,
    ReprocessStage.TOPIC_EXTRACTION: _dispatch_topic_extraction,
    ReprocessStage.SPEAKER_CLUSTERING: _dispatch_speaker_clustering,
}


def dispatch_task_by_name(
    stage: str,
    file_uuid: str,
    file_id: int | None = None,
    user_id: int | None = None,
    *,
    db: Session | None = None,
) -> None:
    """Dispatch a single downstream pipeline task by stage name.

    Args:
        stage: A ``ReprocessStage`` value with a standalone task (see ``STAGE_DISPATCHERS``).
        file_uuid: File UUID string.
        file_id: Internal file ID (read from the DB when a stage needs it and it is None).
        user_id: Owner user ID (read from the DB when a stage needs it and it is None).
        db: The request's session when an endpoint dispatches; a worker passes none.

    Raises:
        ValueError: ``stage`` is not a downstream stage. The API only admits registered
            stages, so this is a caller bug and fails loudly rather than doing nothing.
    """
    try:
        dispatcher = STAGE_DISPATCHERS[ReprocessStage(stage)]
    except (KeyError, ValueError):
        raise ValueError(f"No standalone task for pipeline stage {stage!r}") from None

    if env_bool("SKIP_CELERY"):
        logger.info("Skipping Celery task in test environment")
        return

    dispatcher(file_uuid, file_id, user_id, db)
