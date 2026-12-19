"""Fakes shared by the tests that drive the real ``ChatService.stream_reply`` generator."""

from __future__ import annotations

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
