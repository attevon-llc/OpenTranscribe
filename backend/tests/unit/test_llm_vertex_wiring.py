"""Vertex AI (#382) through the registry: derived endpoint, ADC bearer, options, no key.

Vendor facts, from Google's OpenAI-compatibility page
(https://docs.cloud.google.com/vertex-ai/generative-ai/docs/start/openai): the endpoint is
``https://aiplatform.googleapis.com/v1/projects/{project}/locations/{location}/endpoints/openapi``
with ``location`` ``global`` in Google's samples (a region uses
``{region}-aiplatform.googleapis.com``), the bearer is an access token from Application Default
Credentials, and model ids carry a publisher prefix (``google/gemini-...``). Replayed traffic
and the token lifecycle are ``test_llm_provider_replay.py`` and ``test_llm_vertex_auth.py``.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException
from google.auth.credentials import Credentials
from google.auth.exceptions import DefaultCredentialsError
from pydantic import ValidationError

from app import schemas
from app.api.endpoints.llm.llm_config_helpers import _apply_credential_update
from app.api.endpoints.llm.llm_config_helpers import _apply_provider_options
from app.core.config import settings
from app.core.enums import LLMProvider
from app.core.exceptions import LLMUnavailableError
from app.core.llm_providers import AuthScheme
from app.core.llm_providers import LLMCredentialKind
from app.core.llm_providers import LLMModelDiscovery
from app.core.llm_providers import effective_base_url
from app.core.llm_providers import spec
from app.core.llm_providers import validate_options
from app.services.llm import llm_budget
from app.services.llm import llm_vertex_auth
from app.services.llm.llm_service import LLMService
from app.services.llm.llm_types import LLMConfig

GLOBAL = "https://aiplatform.googleapis.com/v1/projects/my-project-123/locations/global/endpoints/openapi"
REGIONAL = (
    "https://europe-west4-aiplatform.googleapis.com/v1/projects/my-project-123"
    "/locations/europe-west4/endpoints/openapi"
)
OPTIONS = {"project_id": "my-project-123", "region": "global"}


class _Creds(Credentials):
    def refresh(self, request: object) -> None:
        self.token = "ya29.wired"


def test_the_spec_says_what_googles_docs_say() -> None:
    vertex = spec(LLMProvider.VERTEX)

    assert vertex.auth is AuthScheme.GCP_ADC
    assert vertex.credential is LLMCredentialKind.GCP_ADC
    assert vertex.requires_api_key is False
    assert vertex.supports_custom_url is False
    assert vertex.discovery is LLMModelDiscovery.NONE
    assert vertex.accepts_stream_usage_option is False
    assert vertex.catalog is not None
    assert vertex.catalog.default_model == "google/gemini-3.8-flash"
    assert vertex.catalog.default_base_url is None
    assert "global" in vertex.catalog.suggested_regions
    assert {o.name for o in vertex.options} == {"project_id", "region"}


# --- options ------------------------------------------------------------------------------


def test_options_are_normalised_and_the_region_defaults_to_global() -> None:
    assert validate_options("vertex", {"project_id": "  my-project-123 "}) == OPTIONS
    assert validate_options(
        "vertex", {"project_id": "my-project-123", "region": "us-central1"}
    ) == {
        "project_id": "my-project-123",
        "region": "us-central1",
    }
    assert validate_options("vertex", {"project_id": "my-project-123", "region": ""}) == OPTIONS


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"project_id": ""},
        {"project_id": "My-Project-123"},
        {"project_id": "abc"},
        {"project_id": "1my-project"},
        {"project_id": "my-project-"},
        {"project_id": "my-project-123/../x"},
        {"project_id": "my-project-123", "region": "evil.com/x"},
        {"project_id": "my-project-123", "region": "us-central1.evil.com"},
        {"project_id": "my-project-123", "region": "us-central1:443"},
        {"project_id": "my-project-123", "region": "US-CENTRAL1"},
        {"project_id": "my-project-123", "region": "global/x"},
        {"project_id": "my-project-123", "api_key": "x"},
    ],
)
def test_malformed_options_are_refused_without_echoing_the_value(bad: dict[str, str]) -> None:
    with pytest.raises(ValueError) as caught:
        validate_options("vertex", bad)

    echoed = [v for v in bad.values() if len(v) > 3 and v in str(caught.value)]
    assert echoed == []


def test_a_provider_without_options_refuses_them_and_ignores_none() -> None:
    assert validate_options("openai", None) is None
    assert validate_options("openai", {}) is None
    with pytest.raises(ValueError, match="takes no provider options"):
        validate_options("openai", {"project_id": "x"})


# --- the derived endpoint -----------------------------------------------------------------


def test_the_base_url_is_derived_from_the_options() -> None:
    assert effective_base_url("vertex", None, OPTIONS) == GLOBAL
    assert (
        effective_base_url(
            "vertex", None, {"project_id": "my-project-123", "region": "europe-west4"}
        )
        == REGIONAL
    )


def test_a_stored_or_supplied_base_url_cannot_redirect_vertex() -> None:
    assert effective_base_url("vertex", "https://evil.example/v1", OPTIONS) == GLOBAL


def test_incomplete_or_invalid_options_give_no_endpoint() -> None:
    assert effective_base_url("vertex", None, None) is None
    assert effective_base_url("vertex", None, {"project_id": "BAD"}) is None
    with pytest.raises(ValueError, match="Invalid provider configuration"):
        LLMService(LLMConfig(provider=LLMProvider.VERTEX, model="m", base_url=None))


def test_other_providers_keep_their_own_base_url() -> None:
    assert effective_base_url("openai", "https://x.example/v1", None) == "https://x.example/v1"
    assert effective_base_url("not-a-provider", "u", None) == "u"


def test_the_chat_endpoint_hangs_off_the_derived_root() -> None:
    service = LLMService(LLMConfig(provider=LLMProvider.VERTEX, model="m", base_url=GLOBAL))

    assert service.endpoints[LLMProvider.VERTEX] == f"{GLOBAL}/chat/completions"


# --- the bearer ---------------------------------------------------------------------------


def test_the_bearer_is_the_servers_adc_token_and_no_key_is_involved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        llm_vertex_auth, "default_token_source", llm_vertex_auth.AdcTokenSource(resolver=_Creds)
    )
    service = LLMService(
        LLMConfig(provider=LLMProvider.VERTEX, model="m", api_key="ignored-key", base_url=GLOBAL)
    )

    headers = service._get_headers()

    assert headers["Authorization"] == "Bearer ya29.wired"
    assert "ignored-key" not in str(headers)


def test_missing_credentials_are_an_unavailable_error_not_a_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken() -> Credentials:
        raise DefaultCredentialsError("x")

    monkeypatch.setattr(
        llm_vertex_auth, "default_token_source", llm_vertex_auth.AdcTokenSource(resolver=broken)
    )
    service = LLMService(LLMConfig(provider=LLMProvider.VERTEX, model="m", base_url=GLOBAL))

    with pytest.raises(LLMUnavailableError, match="credentials were not found"):
        service.chat_completion([{"role": "user", "content": "hi"}], enforce_budget=False)


def test_a_stream_without_credentials_fails_in_band_before_any_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.fixtures.llm_stream_helpers import drain

    def broken() -> Credentials:
        raise DefaultCredentialsError("x")

    monkeypatch.setattr(
        llm_vertex_auth, "default_token_source", llm_vertex_auth.AdcTokenSource(resolver=broken)
    )
    service = LLMService(LLMConfig(provider=LLMProvider.VERTEX, model="m", base_url=GLOBAL))
    monkeypatch.setattr(service, "_reserve_budget", lambda m, kw: llm_budget.NO_RESERVATION)

    events = drain(service.chat_completion_stream([{"role": "user", "content": "hi"}]))

    assert [e.type for e in events] == ["error"]
    assert "credentials were not found" in events[0].message


def test_the_connection_test_is_a_real_one_token_generation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A models list cannot prove the server's IAM identity may invoke the model; a call can."""
    from tests.fixtures.llm_provider_replay import ReplayServer

    monkeypatch.setattr(settings, "LLM_ALLOW_PRIVATE_ENDPOINTS", True)
    monkeypatch.setattr(
        llm_vertex_auth, "default_token_source", llm_vertex_auth.AdcTokenSource(resolver=_Creds)
    )
    server = ReplayServer("vertex", expected_bearer="ya29.wired").start()
    try:
        service = LLMService(
            LLMConfig(
                provider=LLMProvider.VERTEX,
                model="google/gemini-3.8-flash",
                base_url=f"{server.url}/v1/projects/my-project-123/locations/global/endpoints/openapi",
            )
        )
        ok, message = service.validate_connection()
        assert ok, message
        (sent,) = server.chat_requests()
        assert sent.body is not None
        assert sent.body["max_tokens"] == 5
        assert [r.path for r in server.requests] == [sent.path]
        assert service.health_check() is True
    finally:
        server.stop()


# --- the environment fallback -------------------------------------------------------------


def test_the_environment_fallback_derives_the_endpoint_from_project_and_region(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "LLM_PROVIDER", "vertex")
    monkeypatch.setattr(settings, "VERTEX_MODEL_NAME", "google/gemini-3.8-flash")
    monkeypatch.setattr(settings, "VERTEX_PROJECT_ID", "my-project-123")
    monkeypatch.setattr(settings, "VERTEX_REGION", "europe-west4")

    assert LLMService._resolve_system_provider() == (
        LLMProvider.VERTEX,
        "google/gemini-3.8-flash",
        None,
        REGIONAL,
    )


def test_without_a_project_the_environment_fallback_is_not_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "LLM_PROVIDER", "vertex")
    monkeypatch.setattr(settings, "VERTEX_PROJECT_ID", "")

    assert LLMService._resolve_system_provider() is None


def test_google_cloud_project_fills_the_project_when_vertex_project_id_is_unset(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core.config import Settings

    for name in ("VERTEX_PROJECT_ID", "GOOGLE_CLOUD_PROJECT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TESTING", "1")
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "from-gcp-env-1")
    assert Settings().VERTEX_PROJECT_ID == "from-gcp-env-1"

    monkeypatch.setenv("VERTEX_PROJECT_ID", "explicit-project-1")
    assert Settings().VERTEX_PROJECT_ID == "explicit-project-1"


# --- the API: create and update ------------------------------------------------------------


def _create(**fields: Any) -> schemas.UserLLMSettingsCreate:
    return schemas.UserLLMSettingsCreate(
        name="v", provider=LLMProvider.VERTEX, model_name="google/gemini-3.8-flash", **fields
    )


def test_create_normalises_options_and_refuses_an_api_key() -> None:
    created = _create(provider_options={"project_id": "my-project-123"})

    assert created.provider_options == OPTIONS
    with pytest.raises(ValidationError, match="do not send an API key"):
        _create(provider_options={"project_id": "my-project-123"}, api_key="sk-x")
    with pytest.raises(ValidationError, match="project_id is required"):
        _create()
    with pytest.raises(ValidationError, match="region is not valid"):
        _create(provider_options={"project_id": "my-project-123", "region": "a.b"})


def test_create_refuses_options_for_a_provider_that_takes_none() -> None:
    with pytest.raises(ValidationError, match="takes no provider options"):
        schemas.UserLLMSettingsCreate(
            name="o",
            provider=LLMProvider.OPENAI,
            model_name="gpt-4o-mini",
            provider_options={"project_id": "my-project-123"},
        )


def test_the_connection_test_request_validates_options_too() -> None:
    request = schemas.ConnectionTestRequest(
        provider=LLMProvider.VERTEX,
        model_name="google/gemini-3.8-flash",
        provider_options={"project_id": "my-project-123", "region": "us-central1"},
    )
    assert request.provider_options == {"project_id": "my-project-123", "region": "us-central1"}
    with pytest.raises(ValidationError):
        schemas.ConnectionTestRequest(
            provider=LLMProvider.VERTEX, model_name="m", provider_options={"project_id": "X"}
        )


def _row(provider: str = "vertex", options: dict[str, str] | None = None) -> Any:
    return SimpleNamespace(provider=provider, api_key=None, provider_options=options)


def _update(row: Any, **fields: Any) -> dict[str, Any]:
    body = schemas.UserLLMSettingsUpdate(**fields)
    data = body.model_dump(exclude_unset=True, exclude={"api_key"})
    _apply_credential_update(body, row, data)
    _apply_provider_options(body, row, data)
    return data


def test_update_merges_named_options_over_the_stored_ones() -> None:
    row = _row(options=OPTIONS)

    data = _update(row, provider_options={"region": "us-central1"})

    assert data["provider_options"] == {"project_id": "my-project-123", "region": "us-central1"}


def test_update_without_options_leaves_them_alone() -> None:
    assert "provider_options" not in _update(_row(options=OPTIONS), name="renamed")


def test_changing_to_vertex_starts_from_the_new_options_and_stores_no_key() -> None:
    data = _update(
        _row("openai"), provider="vertex", provider_options={"project_id": "my-project-123"}
    )

    assert data["provider_options"] == OPTIONS
    assert data["api_key"] is None


def test_changing_away_from_vertex_clears_its_options_and_key() -> None:
    data = _update(_row("vertex", OPTIONS), provider="openai")

    assert data["provider_options"] is None
    assert data["api_key"] is None


def test_changing_to_vertex_without_a_project_is_a_422() -> None:
    with pytest.raises(HTTPException) as caught:
        _update(_row("openai"), provider="vertex")

    assert caught.value.status_code == 422
    assert caught.value.detail == "project_id is required"


def test_an_api_key_on_a_vertex_update_is_a_422() -> None:
    with pytest.raises(HTTPException) as caught:
        _update(_row("vertex", OPTIONS), api_key="sk-secret")

    assert caught.value.status_code == 422
    assert "sk-secret" not in str(caught.value.detail)
