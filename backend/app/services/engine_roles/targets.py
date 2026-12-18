"""What a re-drive target is, and the readiness checks targets use.

The table of targets (task type -> how to re-send it) lives in the task layer,
``app/tasks/engine_roles/engine_role_targets.py``, because re-sending a task imports it and ``app.services``
never imports ``app.tasks`` (import-linter's layer contract). A target re-sends its task under
the waiting row's own id, so the task's ``create_task_record`` reuses the row the re-drive
reopened instead of opening a second one.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.services.engine_roles.health import role_ready
from app.services.engine_roles.roles import EngineRole

if TYPE_CHECKING:
    from app.models.media import MediaFile


@dataclass(frozen=True)
class RedriveTarget:
    """How one task type is re-queued.

    Attributes:
        dispatch: Re-send the task for ``(task_id, media_file, countdown_s)``; raises when the
            message could not be published.
        ready: Whether a role this task waits on can serve now.
    """

    dispatch: Callable[[str, MediaFile, int], None]
    ready: Callable[[EngineRole], bool]


def embedder_ready(role: EngineRole) -> bool:
    """Whether search embeddings can be computed now.

    The engine's own ``text.embed`` role when the engine is the embedder (the default); the
    configured provider's own health check when an operator's server (TEI) or OpenSearch ML
    Commons embeds instead, since the engine's health says nothing about those.
    """
    from app.core.config import settings
    from app.services.embeddings.remote_adapter import parse_urls
    from app.services.embeddings.types import PROVIDER_REMOTE

    engine_embeds = settings.SEARCH_EMBEDDING_PROVIDER == PROVIDER_REMOTE and not parse_urls(
        settings.SEARCH_EMBEDDING_REMOTE_URLS
    )
    if role is not EngineRole.TEXT_EMBED or engine_embeds:
        return role_ready(role)
    from app.services.embeddings.factory import get_embedding_provider

    return get_embedding_provider().health().ok
