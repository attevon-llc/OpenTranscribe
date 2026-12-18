"""The LLM redaction detector runs only on a LOCAL model (v0.10.0 plan §6.4).

The detector's job is to FIND the PII, so it sends the transcript to the model unmasked. On
a remote provider that is the very egress redaction exists to prevent. With a remote (or
unplaceable) connection it must make no provider call at all, count the skip, and report
itself as a detector that did not examine the text, so the scan records a coverage gap.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from prometheus_client import REGISTRY

from app.core.enums import LLMTask
from app.services.llm.llm_service import LLMService
from app.services.redaction.detectors.llm import detect_with_llm

SEGMENTS = [{"text": "Call Alice Smith at 555-0100", "words": None}]


class _RecordingService:
    """An ``LLMService`` stand-in that records every provider call it is asked to make."""

    def __init__(self, provider: str, base_url: str | None) -> None:
        self.config = SimpleNamespace(provider=provider, base_url=base_url)
        self.calls: list[Any] = []
        self.closed = False

    def chat_completion(self, messages: list[dict[str, str]], **_: Any) -> SimpleNamespace:
        self.calls.append(messages)
        return SimpleNamespace(content='[{"text": "Alice Smith", "category": "pii"}]')

    def close(self) -> None:
        self.closed = True


def _run(monkeypatch: pytest.MonkeyPatch, service: _RecordingService) -> tuple[dict, list[str]]:
    def create_from_settings(user_id=None, *, task):
        # The detector must ask for ITS connection: the per-task route lets only a local one in.
        assert task is LLMTask.REDACTION_DETECTION
        return service

    monkeypatch.setattr(LLMService, "create_from_settings", staticmethod(create_from_settings))
    failures: list[str] = []
    return detect_with_llm(SEGMENTS, user_id=7, failures=failures), failures


def _skipped() -> float:
    value = REGISTRY.get_sample_value(
        "redaction_llm_detector_skipped_total", {"reason": "remote_provider"}
    )
    return value or 0.0


@pytest.mark.parametrize(
    ("provider", "endpoint"),
    [
        ("openai", None),
        ("anthropic", "https://api.anthropic.com"),
        ("vllm", "https://vllm.example.com/v1"),
        ("", None),
    ],
    ids=["openai", "anthropic", "hosted-vllm", "unplaceable"],
)
def test_a_remote_detector_makes_zero_provider_calls(monkeypatch, provider, endpoint):
    service = _RecordingService(provider, endpoint)
    before = _skipped()

    spans, failures = _run(monkeypatch, service)

    assert service.calls == []
    assert spans == {}
    assert failures == ["llm"], "a skip is a coverage gap, never a clean scan"
    assert _skipped() == before + 1
    assert service.closed is True


def test_a_local_detector_still_runs(monkeypatch):
    """The control: the same detector on a local model calls it and returns its spans."""
    service = _RecordingService("ollama", "http://127.0.0.1:11434/v1")
    before = _skipped()

    spans, failures = _run(monkeypatch, service)

    assert len(service.calls) == 1
    assert [s.category for s in spans[0]] == ["pii"]
    assert failures == []
    assert _skipped() == before
