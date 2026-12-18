"""Groq (#380) through the registry: endpoint, auth, rejected parameters, environment fallback.

Vendor facts, each from Groq's own pages: the OpenAI-compatible base URL, the bearer header and
the four parameters that answer 400 (https://console.groq.com/docs/openai); the default model
and its context window (https://console.groq.com/docs/models). The replayed-traffic half of the
proof is ``test_llm_provider_replay.py``.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.core.config import settings
from app.core.enums import LLMProvider
from app.core.llm_providers import AuthScheme
from app.core.llm_providers import LLMCredentialKind
from app.core.llm_providers import LLMModelDiscovery
from app.core.llm_providers import StreamDialect
from app.core.llm_providers import spec
from app.services.llm.llm_service import LLMService
from app.services.llm.llm_types import LLMConfig

CHAT = "https://api.groq.com/openai/v1/chat/completions"
REJECTED = {"logprobs", "logit_bias", "top_logprobs"}


def _service(base_url: str | None = None, model: str = "openai/gpt-oss-120b") -> LLMService:
    return LLMService(
        LLMConfig(provider=LLMProvider.GROQ, model=model, api_key="gsk_test", base_url=base_url)
    )


def test_the_spec_says_what_groqs_docs_say() -> None:
    groq = spec(LLMProvider.GROQ)

    assert groq.auth is AuthScheme.BEARER
    assert groq.credential is LLMCredentialKind.API_KEY
    assert groq.requires_api_key is True
    assert groq.stream_dialect is StreamDialect.OPENAI_SSE
    assert groq.discovery is LLMModelDiscovery.OPENAI_MODELS
    assert groq.rejected_params == REJECTED
    # Not asserted by any vendor page; stays off until one live call confirms the usage chunk.
    assert groq.accepts_stream_usage_option is False
    assert groq.catalog is not None
    assert groq.catalog.default_model == "openai/gpt-oss-120b"
    assert groq.catalog.max_context_length == 131072


@pytest.mark.parametrize(
    "endpoint",
    [
        None,
        "https://api.groq.com/openai/v1",
        "https://api.groq.com/openai/v1/",
        "  https://api.groq.com/openai/v1  ",
    ],
)
def test_every_spelling_of_the_base_url_reaches_the_chat_endpoint(endpoint: str | None) -> None:
    assert _service(endpoint).endpoints[LLMProvider.GROQ] == CHAT


def test_a_base_url_without_v1_is_completed_not_doubled() -> None:
    assert (
        _service("https://api.groq.com/openai").endpoints[LLMProvider.GROQ]
        == "https://api.groq.com/openai/v1/chat/completions"
    )


def test_the_key_is_a_bearer_token_and_a_blank_key_builds_no_header() -> None:
    assert _service()._get_headers()["Authorization"] == "Bearer gsk_test"
    keyless = LLMService(LLMConfig(provider=LLMProvider.GROQ, model="m", api_key="", base_url=None))
    assert "Authorization" not in keyless._get_headers()
    ok, message = keyless.validate_connection()
    assert ok is False
    assert "API key is required" in message


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"temperature": 0.0},
        {"top_p": 0.9},
        {"max_tokens": 10, "temperature": 1.0},
        {"frequency_penalty": 0.1, "presence_penalty": 0.1},
        {"prefill_json": True, "enable_thinking": False},
    ],
)
def test_no_payload_builder_emits_a_parameter_groq_rejects(kwargs: dict[str, Any]) -> None:
    payload = _service()._prepare_payload([{"role": "user", "content": "hi"}], **kwargs)

    assert not set(payload) & REJECTED
    assert all(set(m) <= {"role", "content"} for m in payload["messages"])


def test_a_future_shared_payload_change_cannot_send_a_rejected_parameter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The guard: even if the shared builder starts emitting one, Groq's spec drops it."""
    service = _service()

    def leaky(messages: list[dict[str, str]], **kwargs: Any) -> dict[str, Any]:
        return {"model": "m", "messages": messages, "logprobs": True, "logit_bias": {"1": 5}}

    monkeypatch.setattr(service, "_prepare_openai_payload", leaky)

    payload = service._prepare_payload([{"role": "user", "content": "hi"}])

    assert payload == {"model": "m", "messages": [{"role": "user", "content": "hi"}]}


def test_a_provider_with_no_rejected_parameters_keeps_its_payload_untouched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = LLMService(LLMConfig(provider=LLMProvider.OPENAI, model="gpt-4o-mini", api_key="k"))
    monkeypatch.setattr(
        service, "_prepare_openai_payload", lambda m, **kw: {"model": "m", "logprobs": True}
    )

    assert service._prepare_payload([])["logprobs"] is True


def test_the_environment_fallback_builds_a_groq_service(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(settings, "GROQ_MODEL_NAME", "openai/gpt-oss-20b")
    monkeypatch.setattr(settings, "GROQ_BASE_URL", "https://api.groq.com/openai/v1")
    monkeypatch.setattr(settings, "GROQ_API_KEY", "gsk_env")

    resolved = LLMService._resolve_system_provider()

    assert resolved == (
        LLMProvider.GROQ,
        "openai/gpt-oss-20b",
        "gsk_env",
        "https://api.groq.com/openai/v1",
    )


def test_without_a_key_the_environment_fallback_is_not_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(settings, "GROQ_API_KEY", "")

    assert LLMService._resolve_system_provider() is None
