"""Fakes shared by the tests that drive the real ``ChatService.stream_reply`` generator."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.services.chat import service as chat_service
from app.services.llm.llm_stream import LLMStreamEvent


class FakeProvider:
    value = "custom"


class FakeConfig:
    provider = FakeProvider()
    model = "test-model"


class FakeLLM:
    """Streams one delta and a stop; any non-streaming call is a test bug."""

    def __init__(self) -> None:
        self.config = FakeConfig()
        self.user_context_window = 32000
        self.response_tokens = 1000

    def chat_completion(self, messages, **_kwargs):
        raise NotImplementedError("the turn under test makes no non-streaming call")

    async def chat_completion_stream(self, messages, cancel_event=None, **_kwargs):
        yield LLMStreamEvent(type="delta", text="An answer.")
        yield LLMStreamEvent(type="done", finish_reason="stop")

    def estimate_tokens(self, text: str) -> int:
        return len(text) // 4


def stub_policy_and_cancel(monkeypatch: pytest.MonkeyPatch) -> None:
    """Turn output redaction off and report no cancellation, so a turn runs untouched."""
    monkeypatch.setattr(
        chat_service,
        "_resolve_output_policy",
        lambda _user_id, _organization_id=None: SimpleNamespace(
            enabled=False, enabled_categories=set()
        ),
    )
    monkeypatch.setattr(chat_service.limits, "is_cancelled", lambda _uuid: False)


async def collect_reply_frames(llm, question: str) -> list[tuple[str, dict]]:
    """Run one ``stream_reply`` turn on ``llm`` and return its ``(event, payload)`` frames.

    Keep-alive comment lines (``:``) are skipped. The caller stubs ``_prepare_context`` and
    ``_finalize_turn`` first; this only fixes the arguments every such turn is started with.
    """
    from app.services.chat.settings import ChatSettings

    frames: list[tuple[str, dict]] = []
    generator = chat_service.ChatService.stream_reply(
        conversation_id=1,
        conversation_uuid="conv-uuid",
        user_id=1,
        organization_id=None,
        question=question,
        history=[],
        file_uuids=None,
        speakers=[],
        settings=ChatSettings(),
        use_context=True,
        system_prompt="SYS",
        search_mode="hybrid",
        temperature=None,
        max_tokens=None,
        top_p=None,
        llm=llm,
        assistant_message_uuid="00000000-0000-0000-0000-0000000000aa",
        user_message_uuid="00000000-0000-0000-0000-0000000000bb",
        is_first_exchange=True,
    )
    async for raw in generator:
        if raw.startswith(":"):
            continue
        name = raw.split("event: ", 1)[1].split("\n", 1)[0]
        frames.append((name, json.loads(raw.split("data: ", 1)[1].strip())))
    return frames
