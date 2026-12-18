"""The provider registry (``app/core/llm_providers.py``) is complete and self-consistent.

Every :class:`LLMProvider` member must resolve every seam from its spec (endpoint, headers,
stream parser, ``stream_options``, environment fallback, catalog), so a provider added to
the enum without a complete spec fails here rather than at a user's first request
(the v0.10.0 design notes). Locality is deliberately NOT a registry fact;
the last tests pin that ``redaction.llm_guard.is_local_provider`` still classifies every
provider outside ``{vllm, ollama, custom}`` remote whatever its ``base_url`` (§16.4).
"""

from types import SimpleNamespace

import pytest

from app.core.config import settings
from app.core.enums import LLMProvider
from app.core.llm_providers import PROVIDERS
from app.core.llm_providers import AuthScheme
from app.core.llm_providers import ConnectionTest
from app.core.llm_providers import LLMCredentialKind
from app.core.llm_providers import ModelsProbe
from app.core.llm_providers import StreamDialect
from app.core.llm_providers import find_spec
from app.core.llm_providers import spec
from app.core.llm_providers import uses_aws_credentials

ALL = list(LLMProvider)
#: The only providers ``is_local_provider`` may ever classify local (by their endpoint).
SELF_HOSTABLE = {LLMProvider.VLLM, LLMProvider.OLLAMA, LLMProvider.CUSTOM}
LOCAL_LOOKING_URLS = [
    "http://localhost:1/v1",
    "http://127.0.0.1:8000/v1",
    "http://10.0.0.5/v1",
    "http://mock-llm:5199/v1",
    None,
]


def test_every_provider_has_exactly_one_spec_keyed_by_itself() -> None:
    assert list(PROVIDERS) == ALL
    for provider, entry in PROVIDERS.items():
        assert entry.provider is provider
        assert spec(provider) is entry
        assert spec(provider.value) is entry


def test_unknown_provider_strings_resolve_to_nothing() -> None:
    assert find_spec("not-a-provider") is None
    assert find_spec(None) is None
    assert find_spec("openai") is PROVIDERS[LLMProvider.OPENAI]
    assert uses_aws_credentials("not-a-provider") is False
    with pytest.raises(ValueError):
        spec("not-a-provider")


@pytest.mark.parametrize("provider", ALL)
def test_every_provider_has_an_endpoint(provider: LLMProvider) -> None:
    entry = spec(provider)
    if entry.url_builder is None:
        assert entry.default_chat_url, f"{provider}: a fixed endpoint needs default_chat_url"
    assert entry.chat_url("https://llm.example.test/v1"), provider


@pytest.mark.parametrize("provider", ALL)
@pytest.mark.parametrize("blank", ["", None])
def test_no_auth_header_is_built_from_a_blank_key(provider: LLMProvider, blank: str | None) -> None:
    assert spec(provider).auth_headers(blank) == {}


#: The header a real key "k" produces under each auth scheme.
EXPECTED_AUTH = {
    AuthScheme.BEARER: {"Authorization": "Bearer k"},
    AuthScheme.X_API_KEY: {"x-api-key": "k", "anthropic-version": "2023-06-01"},
    AuthScheme.NONE: {},
    AuthScheme.AWS_SDK: {},
    # The bearer is minted per request from the server's credentials, not from a stored key.
    AuthScheme.GCP_ADC: {},
}


@pytest.mark.parametrize("provider", ALL)
def test_a_key_is_presented_exactly_as_the_auth_scheme_says(provider: LLMProvider) -> None:
    entry = spec(provider)
    headers = entry.auth_headers("k")
    auth_only = {k: v for k, v in headers.items() if k in {"Authorization", "x-api-key"}}
    expected = {
        k: v for k, v in EXPECTED_AUTH[entry.auth].items() if k in {"Authorization", "x-api-key"}
    }
    assert auth_only == expected
    # A provider that cannot work without a key must present the one it has.
    assert not entry.requires_api_key or auth_only


@pytest.mark.parametrize("provider", ALL)
def test_every_http_provider_has_a_stream_parser(provider: LLMProvider) -> None:
    from app.services.llm.llm_stream import _DIALECT_PARSERS
    from app.services.llm.llm_stream import get_stream_parser

    entry = spec(provider)
    if entry.stream_dialect is StreamDialect.SDK:
        assert entry.connection_test is ConnectionTest.SDK
        assert entry.models_probe is ModelsProbe.NONE
        assert not entry.accepts_stream_usage_option
        return
    assert get_stream_parser(provider.value) is _DIALECT_PARSERS[entry.stream_dialect]


def test_parsers_cover_every_http_dialect() -> None:
    from app.services.llm.llm_stream import _DIALECT_PARSERS

    assert set(_DIALECT_PARSERS) == set(StreamDialect) - {StreamDialect.SDK}


@pytest.mark.parametrize("provider", ALL)
def test_stream_usage_option_follows_the_spec(provider: LLMProvider) -> None:
    from app.services.llm.llm_stream import apply_stream_payload

    payload = apply_stream_payload({"model": "m"}, provider.value)
    assert payload["stream"] is True
    assert ("stream_options" in payload) is spec(provider).accepts_stream_usage_option


@pytest.mark.parametrize("provider", ALL)
def test_env_prefix_names_real_settings(provider: LLMProvider) -> None:
    entry = spec(provider)
    names = [f"{entry.env_prefix}_MODEL_NAME"] if entry.env_prefix is not None else []
    if entry.env_prefix is not None:
        # A derived endpoint (Vertex) is filled from option settings, not a *_BASE_URL.
        names += (
            [o.env_setting for o in entry.options if o.env_setting]
            if entry.options_base_url is not None
            else [f"{entry.env_prefix}_BASE_URL"]
        )
    if entry.env_prefix is not None and entry.credential is LLMCredentialKind.API_KEY:
        names.append(f"{entry.env_prefix}_API_KEY")
    missing = [name for name in names if not hasattr(settings, name)]
    assert missing == []
    # UI-only providers (custom) and SDK providers (Bedrock) have no env prefix.
    assert (entry.env_prefix is None) is (provider in {LLMProvider.CUSTOM, LLMProvider.BEDROCK})


def test_the_credential_blob_and_the_sdk_dialect_go_together() -> None:
    aws = {p for p in ALL if uses_aws_credentials(p)}
    sdk = {p for p in ALL if spec(p).stream_dialect is StreamDialect.SDK}
    assert aws == sdk == {LLMProvider.BEDROCK}


def test_catalog_is_every_provider_but_the_legacy_alias() -> None:
    from app.api.endpoints.llm.llm_provider_catalog import _get_provider_defaults

    catalog = _get_provider_defaults()
    assert {d.provider for d in catalog} == set(LLMProvider) - {LLMProvider.CLAUDE}
    assert len(catalog) == len({d.provider for d in catalog})


def test_catalog_behaviour_fields_come_from_the_spec() -> None:
    from app.api.endpoints.llm.llm_provider_catalog import _get_provider_defaults

    catalog = _get_provider_defaults()
    assert catalog
    for entry in catalog:
        provider_spec = spec(entry.provider)
        assert provider_spec.catalog is not None
        assert entry.requires_api_key is provider_spec.requires_api_key
        assert entry.supports_custom_url is provider_spec.supports_custom_url
        assert entry.credential_kind is provider_spec.credential
        assert entry.discovery is provider_spec.discovery
        assert entry.base_url_hint is provider_spec.catalog.base_url_hint
        assert entry.rejected_params == sorted(provider_spec.rejected_params)
        assert entry.note_keys == list(provider_spec.catalog.note_keys)


@pytest.mark.parametrize("provider", sorted(set(LLMProvider) - SELF_HOSTABLE))
@pytest.mark.parametrize("endpoint", LOCAL_LOOKING_URLS)
def test_every_hosted_provider_is_remote_for_any_base_url(
    provider: LLMProvider, endpoint: str | None
) -> None:
    from app.services.redaction.llm_guard import is_local_provider

    assert is_local_provider(SimpleNamespace(provider=provider, base_url=endpoint)) is False


def test_the_self_hostable_set_is_what_llm_guard_may_call_local() -> None:
    """Control: a loopback ``vllm`` IS local, so the remote assertions above can fail."""
    from app.services.redaction.llm_guard import is_local_provider

    local = SimpleNamespace(provider=LLMProvider.VLLM, base_url="http://127.0.0.1:8000/v1")
    assert is_local_provider(local) is True


def test_every_catalog_string_exists_in_all_twelve_locales() -> None:
    """A provider's display name and each note it names must be translated, not just present."""
    import json
    from pathlib import Path

    locales = Path(__file__).resolve().parents[3] / "frontend" / "src" / "lib" / "i18n" / "locales"
    files = sorted(locales.glob("*.json"))
    assert [f.stem for f in files] == [
        "ar",
        "de",
        "en",
        "es",
        "fr",
        "it",
        "ja",
        "ko",
        "nl",
        "pt",
        "ru",
        "zh",
    ]
    wanted = {
        key
        for entry in PROVIDERS.values()
        if entry.catalog is not None
        for key in (f"llm.provider.{entry.provider.value}", *entry.catalog.note_keys)
    }
    assert any(k.startswith("llm.note.") for k in wanted)
    for path in files:
        present = json.loads(path.read_text(encoding="utf-8"))
        assert sorted(wanted - present.keys()) == [], path.name
