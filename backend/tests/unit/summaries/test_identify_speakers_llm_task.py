"""``identify-speakers`` checks the LLM connection of the task it starts (audit D5).

The route checked ``LLMTask.SUMMARY`` while the Celery task it queues resolves its provider for
``LLMTask.SPEAKER_SUGGESTIONS``. With the two tasks assigned to different connections the check
answered for the wrong one.
"""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.api.endpoints.summaries import summarization
from app.core.enums import LLMTask
from app.models.user import User
from app.services.access.request_context import RequestContext

pytestmark = pytest.mark.unit


def test_the_availability_check_asks_about_the_task_that_will_run(monkeypatch):
    file_uuid = str(uuid.uuid4())
    asked: list[LLMTask] = []

    async def fake_available(*, user_id: int, task: LLMTask) -> bool:
        asked.append(task)
        return True

    monkeypatch.setattr(
        summarization, "_identify_speakers_preconditions", lambda *a, **k: (1, file_uuid, 2)
    )
    monkeypatch.setattr(summarization, "is_llm_available", fake_available)
    monkeypatch.setattr(
        summarization,
        "identify_speakers_llm_task",
        SimpleNamespace(delay=lambda **_: SimpleNamespace(id="task-1")),
    )

    user = User(id=3)
    asyncio.run(
        summarization.identify_speakers(
            file_uuid=file_uuid,
            current_user=user,
            ctx=RequestContext(user=user, org_id=None),
            db=MagicMock(),
        )
    )

    assert asked == [LLMTask.SPEAKER_SUGGESTIONS]
