"""Tinfoil (#378) through the registry: endpoint, chat-only discovery, honest attestation scope.

Facts: base URL ``https://inference.tinfoil.sh/v1`` and the public typed ``/v1/models`` list
(live probe 2026-12-06, plan section 8.4); verification is done by Tinfoil's SDK or proxy and
"OpenAI-compatible clients don't perform connection-time attestation themselves"
(https://docs.tinfoil.sh/tutorials/coding-agents, https://docs.tinfoil.sh/verification/attestation-architecture).
This server is such a client, so the registry entry makes no verification claim; the provider
note says so and names the proxy. Replayed traffic: ``test_llm_provider_replay.py``.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.api.endpoints.llm.llm_model_discovery import _chat_models_only
from app.api.endpoints.llm.llm_model_discovery import _fetch_and_parse_models
from app.core.config import settings
from app.core.enums import LLMProvider
from app.core.llm_providers import AuthScheme
from app.core.llm_providers import LLMModelDiscovery
from app.core.llm_providers import spec
from app.services.llm.llm_service import LLMService
from app.services.llm.llm_types import LLMConfig
from app.services.redaction.llm_guard import is_local_provider
from app.utils.url_validation import resolve_pinned_target
from tests.fixtures.llm_provider_replay import ReplayServer

CHAT = "https://inference.tinfoil.sh/v1/chat/completions"
PROXY = "http://127.0.0.1:3301/v1"


def _service(base_url: str | None = None) -> LLMService:
    return LLMService(
        LLMConfig(
            provider=LLMProvider.TINFOIL, model="gpt-oss-120b", api_key="tf_x", base_url=base_url
        )
    )


def test_the_spec_makes_no_verification_claim() -> None:
    tinfoil = spec(LLMProvider.TINFOIL)

    assert tinfoil.auth is AuthScheme.BEARER
    assert tinfoil.requires_api_key is True
    assert tinfoil.discovery is LLMModelDiscovery.OPENAI_MODELS
    assert tinfoil.accepts_stream_usage_option is False
    assert tinfoil.catalog is not None
    assert tinfoil.catalog.default_model == "gpt-oss-120b"
    assert tinfoil.catalog.default_base_url == "https://inference.tinfoil.sh/v1"
    assert tinfoil.catalog.note_keys == ("llm.note.tinfoil.attestation",)
    assert "does not verify" in tinfoil.catalog.description


@pytest.mark.parametrize(
    "endpoint", [None, "https://inference.tinfoil.sh/v1", "https://inference.tinfoil.sh/v1/"]
)
def test_the_endpoint_is_the_vendors(endpoint: str | None) -> None:
    assert _service(endpoint).endpoints[LLMProvider.TINFOIL] == CHAT


def test_the_local_proxy_is_reachable_but_still_remote() -> None:
    """Pointing at the Tinfoil proxy on loopback must not make the provider local (R1, R2)."""
    assert _service(PROXY).endpoints[LLMProvider.TINFOIL] == f"{PROXY}/chat/completions"
    assert is_local_provider(SimpleNamespace(provider="tinfoil", base_url=PROXY)) is False


def test_discovery_keeps_only_chat_models() -> None:
    raw = [
        {"id": "gpt-oss-120b", "type": "chat"},
        {"id": "nomic-embed-text", "type": "embedding"},
        {"id": "whisper-large-v3-turbo", "type": "audio"},
    ]

    assert _chat_models_only(raw) == [{"id": "gpt-oss-120b", "type": "chat"}]


def test_an_untyped_list_is_returned_whole() -> None:
    untyped = [{"id": "gpt-4o"}, {"id": "gpt-4o-mini"}]

    assert _chat_models_only(untyped) is untyped


def test_a_typed_list_with_no_chat_entry_is_not_emptied() -> None:
    odd = [{"id": "a", "type": "completion"}]

    assert _chat_models_only(odd) is odd


def test_discovery_against_the_recorded_list_offers_only_chat_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "LLM_ALLOW_PRIVATE_ENDPOINTS", True)
    server = ReplayServer("tinfoil", expected_bearer="tf_x").start()
    try:
        target, reason = resolve_pinned_target(f"{server.url}/v1/models", allow_private=True)
        assert target is not None, reason
        result = asyncio.run(
            _fetch_and_parse_models(
                target,
                {"Authorization": "Bearer tf_x"},
                f"{server.url}/v1",
                spec(LLMProvider.TINFOIL),
            )
        )
    finally:
        server.stop()

    assert result["success"] is True
    assert [m["id"] for m in result["models"]] == ["gpt-oss-120b", "gemma4-31b"]


def test_the_environment_fallback_builds_a_tinfoil_service(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "LLM_PROVIDER", "tinfoil")
    monkeypatch.setattr(settings, "TINFOIL_MODEL_NAME", "gpt-oss-120b")
    monkeypatch.setattr(settings, "TINFOIL_BASE_URL", "https://inference.tinfoil.sh/v1")
    monkeypatch.setattr(settings, "TINFOIL_API_KEY", "tf_env")

    assert LLMService._resolve_system_provider() == (
        LLMProvider.TINFOIL,
        "gpt-oss-120b",
        "tf_env",
        "https://inference.tinfoil.sh/v1",
    )
