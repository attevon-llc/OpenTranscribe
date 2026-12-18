"""``LLMService.health_check`` probes the server ``chat_completion`` actually posts to.

``is_llm_available`` gates chat and the AI panels on this check. It used to build its URL
from ``base_url`` alone, so two working configurations read as "no AI provider":

* a provider with a fixed or default endpoint and no ``base_url`` (Anthropic, OpenAI,
  OpenRouter) failed with "No base URL configured" while every real call succeeded;
* an Anthropic model named by its alias (``claude-haiku-4-5``) failed the exact-match test
  against ``GET /v1/models``, which lists dated snapshots (``claude-haiku-4-5-20251001``).
  Anthropic's retrieve endpoint (``GET /v1/models/{id}``) resolves aliases, so that is the
  probe for it.

The HTTP layer is replaced at the pinning seam only: the URL the check chose and the
status it was answered with are what the tests observe.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from dataclasses import field
from types import SimpleNamespace
from typing import Any

import pytest

from app.services.llm import llm_service as llm_module
from app.utils import url_validation


class _Answer:
    def __init__(self, status: int, body: dict[str, Any] | None = None) -> None:
        self.status_code = status
        self._body = body or {}

    def json(self) -> dict[str, Any]:
        return self._body


@dataclass
class _Probe:
    urls: list[str] = field(default_factory=list)
    answer: _Answer = field(default_factory=lambda: _Answer(200))


@pytest.fixture
def probe(monkeypatch) -> _Probe:
    """Record the URL fetched and answer with ``probe.answer``."""
    seen = _Probe()

    def resolve(url: str, allow_private: bool = False):
        return SimpleNamespace(url=url, headers={}), None

    @contextmanager
    def session(target) -> Iterator[Any]:
        def get(url: str, **_: Any) -> _Answer:
            seen.urls.append(url)
            return seen.answer

        yield SimpleNamespace(get=get)

    monkeypatch.setattr(url_validation, "resolve_pinned_target", resolve)
    monkeypatch.setattr(url_validation, "pinned_requests_session", session)
    return seen


def _service(provider: llm_module.LLMProvider, model: str, base_url: str | None = None):
    return llm_module.LLMService(
        llm_module.LLMConfig(provider=provider, model=model, api_key="k", base_url=base_url)
    )


def test_anthropic_without_a_base_url_probes_the_fixed_endpoint_by_model(probe):
    service = _service(llm_module.LLMProvider.ANTHROPIC, "claude-haiku-4-5")

    assert service.health_check() is True
    assert probe.urls == ["https://api.anthropic.com/v1/models/claude-haiku-4-5"]


def test_an_anthropic_model_the_api_does_not_know_is_unavailable(probe):
    probe.answer = _Answer(404)
    service = _service(llm_module.LLMProvider.ANTHROPIC, "claude-not-a-model")

    assert service.health_check() is False


def test_openai_without_a_base_url_probes_the_default_endpoint(probe):
    probe.answer = _Answer(200, {"data": [{"id": "gpt-x"}]})
    service = _service(llm_module.LLMProvider.OPENAI, "gpt-x")

    assert service.health_check() is True
    assert probe.urls == ["https://api.openai.com/v1/models"]


def test_a_listing_server_must_still_list_the_configured_model(probe):
    probe.answer = _Answer(200, {"data": [{"id": "other-model"}]})
    service = _service(llm_module.LLMProvider.VLLM, "served-model", "http://vllm.example:8000/v1")

    assert service.health_check() is False
    assert probe.urls == ["http://vllm.example:8000/v1/models"]
