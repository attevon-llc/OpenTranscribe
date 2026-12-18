"""The chat message stream and the two budget answers: exact frames, headers and fields.

The SPA parses these by name (``event:`` lines, JSON keys), so the tests compare whole values.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from typing import cast
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest

from app.api.endpoints.chat import budget
from app.api.endpoints.chat import messages
from app.schemas.chat import ChatScope
from app.services.access.request_context import RequestContext


def _drain(response: Any) -> list[str]:
    async def _collect() -> list[str]:
        return [frame async for frame in response.body_iterator]

    return asyncio.run(_collect())


def test_a_stream_is_event_stream_with_the_unbuffered_headers() -> None:
    async def _frames(**_kwargs: Any):
        yield "event: token\ndata: {}\n\n"

    with patch.object(messages.ChatService, "stream_reply", _frames):
        response = messages._streaming_response({}, user_id=1)
        frames = _drain(response)

    assert response.media_type == "text/event-stream"
    assert {k: v for k, v in response.headers.items() if k != "content-type"} == {
        "cache-control": "no-cache",
        "connection": "keep-alive",
        "x-accel-buffering": "no",
    }
    assert frames == ["event: token\ndata: {}\n\n"]


def test_a_failure_after_the_stream_opened_is_one_error_frame() -> None:
    async def _boom(**_kwargs: Any):
        raise RuntimeError("provider down")
        yield ""

    with patch.object(messages.ChatService, "stream_reply", _boom):
        response = messages._streaming_response({}, user_id=1)
        frames = _drain(response)

    assert frames == [
        'event: error\ndata: {"code": "provider_error", "message": "Generation failed."}\n\n'
    ]


@pytest.mark.parametrize(
    ("pct", "level"),
    [(None, "unknown"), (0.0, "ok"), (69.9, "ok"), (70.0, "warn"), (99.9, "warn"), (100.0, "over")],
)
def test_the_estimate_warning_levels(pct: float | None, level: str) -> None:
    assert budget._estimate_warning_level(pct) == level


def test_the_estimate_answer_has_exactly_these_fields() -> None:
    ctx = cast(RequestContext, SimpleNamespace(user=SimpleNamespace(id=1), org_id=None))
    llm = SimpleNamespace(user_context_window=7000)
    with (
        patch.object(budget, "resolve_llm_config_id", return_value=None),
        patch.object(budget, "count_scope_files", return_value=5),
        patch.object(budget.LLMService, "create_from_settings", return_value=llm),
    ):
        answer = budget.estimate_context(
            body=ChatScope(),
            assumed_context_window=None,
            llm_config_uuid=None,
            db=MagicMock(),
            ctx=ctx,
        )

    assert answer.model_dump() == {
        "file_count": 5,
        "estimated_tokens": 3500,
        "context_window": 7000,
        "context_window_source": "model",
        "context_window_unknown_reason": None,
        "pct": 50.0,
        "warning_level": "ok",
    }
