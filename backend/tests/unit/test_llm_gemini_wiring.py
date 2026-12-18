"""Gemini (#379) through the registry: the OpenAI-compatible root, model ids, discovery.

Vendor facts, from Google's pages: the base URL ``.../v1beta/openai/`` and bearer auth
(https://aistudio.google.com/docs/openai), the model list at ``.../openai/models``, and that
unpaid keys let Google use prompts (https://aistudio.google.com/docs/terms). The URL the
generic ``<base>/v1/chat/completions`` rule would build for that root is wrong, which is why
Gemini has its own URL builder; these tests pin that. Replayed traffic is
``test_llm_provider_replay.py``.
"""

from __future__ import annotations

import asyncio

import pytest

from app.api.endpoints.llm.llm_model_discovery import _fetch_and_parse_models
from app.api.endpoints.llm.llm_model_discovery import _models_url
from app.core.config import settings
from app.core.enums import LLMProvider
from app.core.llm_providers import AuthScheme
from app.core.llm_providers import LLMModelDiscovery
from app.core.llm_providers import find_spec
from app.core.llm_providers import spec
from app.services.llm.llm_service import LLMService
from app.services.llm.llm_types import LLMConfig
from app.utils.url_validation import resolve_pinned_target
from tests.fixtures.llm_provider_replay import ReplayServer

ROOT = "https://generativelanguage.googleapis.com/v1beta/openai"
CHAT = f"{ROOT}/chat/completions"


def _service(base_url: str | None = None) -> LLMService:
    return LLMService(
        LLMConfig(
            provider=LLMProvider.GEMINI,
            model="gemini-3.8-flash",
            api_key="AIza-test",
            base_url=base_url,
        )
    )


def test_the_spec_says_what_googles_docs_say() -> None:
    gemini = spec(LLMProvider.GEMINI)

    assert gemini.auth is AuthScheme.BEARER
    assert gemini.requires_api_key is True
    assert gemini.discovery is LLMModelDiscovery.OPENAI_MODELS
    assert gemini.listed_model_prefix == "models/"
    assert gemini.accepts_stream_usage_option is False
    assert gemini.catalog is not None
    assert gemini.catalog.default_base_url == f"{ROOT}/"
    assert gemini.catalog.default_model == "gemini-3.8-flash"
    assert gemini.catalog.max_context_length == 1048576
    assert gemini.catalog.note_keys == ("llm.note.gemini.paidKey",)


@pytest.mark.parametrize("endpoint", [None, f"{ROOT}/", ROOT, f"  {ROOT}/  "])
def test_every_spelling_of_the_root_reaches_the_chat_endpoint(endpoint: str | None) -> None:
    assert _service(endpoint).endpoints[LLMProvider.GEMINI] == CHAT


def test_the_generic_openai_rule_would_have_built_the_wrong_url() -> None:
    from app.core.llm_providers import openai_chat_url

    assert openai_chat_url(f"{ROOT}/") != CHAT


def test_the_key_is_a_bearer_token() -> None:
    assert _service()._get_headers()["Authorization"] == "Bearer AIza-test"


def test_penalties_and_logprobs_are_never_sent() -> None:
    payload = _service()._prepare_payload(
        [{"role": "user", "content": "hi"}], frequency_penalty=0.2, presence_penalty=0.2
    )

    assert not set(payload) & spec(LLMProvider.GEMINI).rejected_params


def test_the_models_list_is_beside_the_chat_endpoint() -> None:
    gemini = spec(LLMProvider.GEMINI)

    assert gemini.models_url(f"{ROOT}/") == f"{ROOT}/models"
    assert _models_url(f"{ROOT}/", gemini) == f"{ROOT}/models"
    # Without the registry the legacy rule completes the base with /v1, which is wrong here.
    assert _models_url(f"{ROOT}/", None) == f"{ROOT}/v1/models"


def test_listed_ids_lose_the_models_prefix_to_become_callable() -> None:
    gemini = spec(LLMProvider.GEMINI)

    assert gemini.callable_model_id("models/gemini-3.8-flash") == "gemini-3.8-flash"
    assert gemini.callable_model_id("gemini-3.8-flash") == "gemini-3.8-flash"
    assert spec(LLMProvider.OPENAI).callable_model_id("models/x") == "models/x"
    assert find_spec("gemini") is gemini


def test_discovery_returns_ids_the_chat_endpoint_accepts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "LLM_ALLOW_PRIVATE_ENDPOINTS", True)
    server = ReplayServer("gemini", expected_bearer="AIza-test").start()
    try:
        url = f"{server.url}/v1beta/openai/models"
        target, reason = resolve_pinned_target(url, allow_private=True)
        assert target is not None, reason

        result = asyncio.run(
            _fetch_and_parse_models(
                target,
                {"Authorization": "Bearer AIza-test"},
                f"{server.url}/v1beta/openai/",
                spec(LLMProvider.GEMINI),
            )
        )
    finally:
        server.stop()

    assert result["success"] is True
    assert [m["id"] for m in result["models"]] == ["gemini-3.8-flash", "gemini-4-hydrogen"]
    assert [m["name"] for m in result["models"]] == ["gemini-3.8-flash", "gemini-4-hydrogen"]


def test_the_health_check_finds_the_model_in_a_prefixed_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The list says ``models/gemini-3.8-flash``; the configured id has no prefix."""
    monkeypatch.setattr(settings, "LLM_ALLOW_PRIVATE_ENDPOINTS", True)
    server = ReplayServer("gemini", expected_bearer="AIza-test").start()
    try:
        service = LLMService(
            LLMConfig(
                provider=LLMProvider.GEMINI,
                model="gemini-3.8-flash",
                api_key="AIza-test",
                base_url=f"{server.url}/v1beta/openai/",
            )
        )
        assert service.health_check() is True
        service.config.model = "gemini-9-nonexistent"
        assert service.health_check() is False
    finally:
        server.stop()


def test_the_environment_fallback_builds_a_gemini_service(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "LLM_PROVIDER", "gemini")
    monkeypatch.setattr(settings, "GEMINI_MODEL_NAME", "gemini-3.8-flash")
    monkeypatch.setattr(settings, "GEMINI_BASE_URL", f"{ROOT}/")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "AIza-env")

    assert LLMService._resolve_system_provider() == (
        LLMProvider.GEMINI,
        "gemini-3.8-flash",
        "AIza-env",
        f"{ROOT}/",
    )
