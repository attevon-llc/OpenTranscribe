"""The tasks that park as waiting on an engine role, and how each is re-sent.

Keyed by ``Task.task_type``; handed to ``engine_roles.redrive.redrive_waiting`` by
``system.health_check``. In the task layer because re-sending a task imports it. Task modules are
imported inside the functions so the health check does not load every task module at import.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.services.engine_roles.health import role_ready
from app.services.engine_roles.targets import RedriveTarget
from app.services.engine_roles.targets import embedder_ready

if TYPE_CHECKING:
    from app.models.media import MediaFile

SEARCH_INDEXING = "search_indexing"
SPEAKER_EMBEDDING = "speaker_embedding"


def _dispatch_search_index(task_id: str, media_file: MediaFile, countdown: int) -> None:
    from app.core.queues import EmbeddingPriority
    from app.tasks.search_indexing_task import index_transcript_search_task

    index_transcript_search_task.apply_async(
        kwargs={
            "file_id": int(media_file.id),
            "file_uuid": str(media_file.uuid),
            "user_id": int(media_file.user_id),
        },
        task_id=task_id,
        countdown=countdown,
        priority=EmbeddingPriority.PIPELINE_RETRY,
    )


def _dispatch_voiceprints(task_id: str, media_file: MediaFile, countdown: int) -> None:
    from app.tasks.speaker_embedding_task import extract_speaker_embeddings_task

    # The transcription run was closed when this stage parked, so the re-run closes nothing.
    extract_speaker_embeddings_task.apply_async(
        kwargs={"file_uuid": str(media_file.uuid), "closes_pipeline": False},
        task_id=task_id,
        countdown=countdown,
    )


def redrive_targets() -> dict[str, RedriveTarget]:
    """Every task type that can wait on an engine role, by ``Task.task_type``."""
    return {
        SEARCH_INDEXING: RedriveTarget(_dispatch_search_index, embedder_ready),
        SPEAKER_EMBEDDING: RedriveTarget(_dispatch_voiceprints, role_ready),
    }
