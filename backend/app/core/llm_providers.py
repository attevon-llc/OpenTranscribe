"""The LLM provider registry: one record per provider holding every fact a seam used to branch on.

Every place that once asked ``if provider == LLMProvider.X`` (endpoint map, headers, payload
shape, stream parser, ``stream_options``, connection test, health probe, environment fallback,
stored-credential shape, catalog) now reads the provider's :class:`ProviderSpec` instead, so a
new provider is one entry here plus its catalog copy, not a dozen edits across the service
(``docs/design/v0100_plan.md`` §4). The pattern is the AI SDK's provider registry
(https://ai-sdk.dev/docs/reference/ai-sdk-core/provider-registry): one registered record per
provider, resolved by id. LiteLLM and the ``openai`` client were considered and rejected as a
second request path beside the pinned transport (plan §4.4).

Pure data plus tiny accessors: no I/O, no database, importable from any layer. It lives in
``app.core`` because ``app.schemas`` (the catalog response) and ``app.models`` (the stored
credential shape) read it, and the import-linter layer contract forbids them from importing
``app.services``.

Two kinds of fact deliberately stay OUT of the spec:

* **Locality.** ``services.redaction.llm_guard.is_local_provider`` is the only authority on
  whether a provider's endpoint is on this machine (root ``CLAUDE.md``, "Chat retrieval trap").
  A registry flag would be a second answer.
* **Measured capabilities.** ``llm_reasoning.PROBEABLE_PROVIDERS`` and
  ``llm_context_window.DISCOVERABLE_PROVIDERS`` list providers a live measurement earned, which
  is a different kind of fact from a static vendor property.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from app.core.enums import LLMProvider
from app.core.llm_defaults import BEDROCK_REGIONS
from app.core.llm_defaults import BEDROCK_SUGGESTED_MODELS
from app.core.llm_defaults import DEFAULT_BEDROCK_MODEL_ID

#: The Messages API version header every Anthropic request carries.
ANTHROPIC_VERSION = "2023-06-01"


class AuthScheme(StrEnum):
    """How a stored API key is presented on the request."""

    #: ``Authorization: Bearer <key>``.
    BEARER = "bearer"
    #: Anthropic: ``x-api-key: <key>`` plus ``anthropic-version``.
    X_API_KEY = "x_api_key"
    #: No auth header, even when a key is stored (Ollama's native API takes none).
    NONE = "none"
    #: The vendor SDK signs the request from AWS credentials; no header is built here.
    AWS_SDK = "aws_sdk"
    #: ``Authorization: Bearer <access token>`` minted from the server's Google Application
    #: Default Credentials per request (``services/llm_vertex_auth``); no key is stored.
    GCP_ADC = "gcp_adc"


class StreamDialect(StrEnum):
    """The provider's wire API: request shape, response shape and stream framing together."""

    OPENAI_SSE = "openai_sse"
    ANTHROPIC_SSE = "anthropic_sse"
    OLLAMA_NDJSON = "ollama_ndjson"
    #: Reached through a vendor SDK, not an HTTP endpoint this service POSTs to.
    SDK = "sdk"


class LLMModelDiscovery(StrEnum):
    """Which model-listing route the settings UI calls for this provider."""

    OPENAI_MODELS = "openai_models"
    OLLAMA_TAGS = "ollama_tags"
    ANTHROPIC_MODELS = "anthropic_models"
    NONE = "none"


class LLMCredentialKind(StrEnum):
    """What the configuration row's ``api_key`` column holds."""

    #: An API key (optional unless ``requires_api_key``).
    API_KEY = "api_key"
    #: An encrypted JSON blob of AWS region and credentials (``services/bedrock_settings``).
    AWS = "aws"
    #: Nothing is stored: the server's own Google Application Default Credentials sign in.
    GCP_ADC = "gcp_adc"
    #: Nothing the provider uses.
    NONE = "none"


class LLMBaseUrlHint(StrEnum):
    """What the settings UI should expect in the base-URL field."""

    #: A self-hosted server, usually on this machine or the LAN.
    LOCAL = "local"
    #: The vendor's public endpoint, prefilled and overridable.
    CLOUD = "cloud"
    #: No base URL: the endpoint is fixed or resolved by an SDK.
    NONE = "none"


class ModelsProbe(StrEnum):
    """How the health check asks the server about the configured model."""

    #: ``GET`` the models list next to the chat endpoint and look for the model id.
    LIST = "list"
    #: ``GET /models/{id}``: a 200 is the model answering (Anthropic resolves aliases here).
    RETRIEVE = "retrieve"
    #: No HTTP probe: the SDK call is gated by its own configuration.
    NONE = "none"


class ConnectionTest(StrEnum):
    """What "Test connection" sends."""

    #: Fetch the models URL on the server chat requests go to.
    MODELS_PROBE = "models_probe"
    #: A one-word chat request through the exact path a real turn takes.
    CHAT_PING = "chat_ping"
    #: The vendor SDK's own check (``llm_bedrock.check_connection``).
    SDK = "sdk"


class PayloadQuirk(StrEnum):
    """A request-shape rule that holds for some providers of a dialect and not others."""

    #: OpenAI reasoning models (o1/o3/o4/gpt-5) reject sampling parameters; omit them.
    OPENAI_REASONING_MODELS = "openai_reasoning_models"
    #: vLLM: default sampling penalties and ``chat_template_kwargs.enable_thinking`` (#439, #64).
    VLLM_SAMPLING_AND_THINKING = "vllm_sampling_and_thinking"


def openai_chat_url(base_url: str) -> str:
    """``<base>/v1/chat/completions``, not doubling a ``/v1`` the base already ends with."""
    clean_url = base_url.strip().rstrip("/")
    if clean_url.endswith("/v1"):
        return f"{clean_url}/chat/completions"
    return f"{clean_url}/v1/chat/completions"


def append_chat_completions(base_url: str) -> str:
    """``<base>/chat/completions``: the base already carries its own version path.

    For vendors whose OpenAI-compatible root is not ``.../v1`` (Gemini's
    ``/v1beta/openai/``), where :func:`openai_chat_url` would insert a wrong ``/v1``.
    """
    return f"{base_url.strip().rstrip('/')}/chat/completions"


def ollama_chat_url(base_url: str) -> str:
    """Ollama's native ``<base>/api/chat``; a trailing ``/v1`` (its OpenAI layer) is dropped."""
    clean_url = base_url.strip().rstrip("/")
    if clean_url.endswith("/v1"):
        clean_url = clean_url[:-3]
    return f"{clean_url}/api/chat"


def _openrouter_headers() -> dict[str, str]:
    """OpenRouter's optional app attribution headers (its "App Attribution" docs)."""
    from app.core.config import settings

    headers = {}
    if settings.OPENROUTER_HTTP_REFERER:
        headers["HTTP-Referer"] = settings.OPENROUTER_HTTP_REFERER
    headers["X-Title"] = "OpenTranscribe"
    return headers


@dataclass(frozen=True)
class OptionField:
    """A non-secret setting a provider needs besides its credential (Vertex: project, region).

    Stored in ``user_llm_settings.provider_options``; validated here so no provider-specific
    column or schema branch is needed.
    """

    name: str
    #: i18n keys for the settings form's label and help text.
    label_key: str
    help_key: str
    #: The whole value must match (``re.fullmatch``); also what keeps it safe inside a URL.
    pattern: str
    required: bool = True
    default: str | None = None
    suggested: tuple[str, ...] = ()
    #: The ``settings`` attribute that fills it for the environment-selected system provider.
    env_setting: str | None = None


def _vertex_base_url(options: Mapping[str, str]) -> str:
    """Vertex's OpenAI-compatible root for ``project_id`` and ``region``.

    ``global`` uses the unprefixed host; a region uses ``<region>-aiplatform.googleapis.com``
    (https://docs.cloud.google.com/vertex-ai/generative-ai/docs/start/openai). The options are
    pattern-checked, so neither can add a path, port or host.
    """
    project, region = options["project_id"], options["region"]
    host = (
        "aiplatform.googleapis.com" if region == "global" else f"{region}-aiplatform.googleapis.com"
    )
    return f"https://{host}/v1/projects/{project}/locations/{region}/endpoints/openapi"


@dataclass(frozen=True)
class CatalogEntry:
    """What ``GET /llm-settings/providers`` shows for a provider (copy, not behaviour)."""

    default_model: str
    default_base_url: str | None
    max_context_length: int | None
    description: str
    base_url_hint: LLMBaseUrlHint
    suggested_regions: tuple[str, ...] = ()
    suggested_models: tuple[str, ...] = ()
    #: i18n keys of provider notes the settings UI renders (data-use, paid key, ...).
    note_keys: tuple[str, ...] = ()


@dataclass(frozen=True)
class ProviderSpec:
    """Every static fact about one provider that the LLM seams read."""

    provider: LLMProvider
    #: The chat endpoint when no ``base_url`` is configured; ``None`` = one must be configured.
    default_chat_url: str | None
    #: ``base_url`` -> chat endpoint; ``None`` = the endpoint is fixed (``base_url`` ignored).
    url_builder: Callable[[str], str] | None
    auth: AuthScheme
    credential: LLMCredentialKind
    #: A blank key is refused locally rather than sent for the remote to reject.
    requires_api_key: bool
    stream_dialect: StreamDialect
    #: Accepts ``stream_options: {"include_usage": true}``. "custom" OpenAI-clones often 400 on
    #: unknown keys, so it is off there and token counts fall back to estimates.
    accepts_stream_usage_option: bool
    discovery: LLMModelDiscovery
    models_probe: ModelsProbe
    connection_test: ConnectionTest
    #: The settings UI offers a base-URL field.
    supports_custom_url: bool
    #: ``GROQ`` -> ``GROQ_MODEL_NAME`` / ``GROQ_BASE_URL`` / ``GROQ_API_KEY`` for the
    #: environment-selected system provider; ``None`` = configurable only in the UI.
    env_prefix: str | None
    #: Shipped placeholder values that mean "not configured" in the environment fallback.
    env_placeholder_models: frozenset[str] = frozenset()
    env_placeholder_urls: frozenset[str] = frozenset()
    #: Added beside the auth header when a key is presented.
    extra_headers: Callable[[], dict[str, str]] | None = None
    payload_quirks: frozenset[PayloadQuirk] = frozenset()
    #: Top-level payload keys the vendor answers with a 400. The payload builder never sets
    #: one, and ``_prepare_payload`` drops any a future shared change adds.
    rejected_params: frozenset[str] = frozenset()
    #: Prefix the vendor's models list puts on every id but its chat endpoint does not take
    #: (Gemini lists ``models/gemini-3.8-flash`` and is called with ``gemini-3.8-flash``).
    listed_model_prefix: str = ""
    #: Non-secret settings the provider needs (see :class:`OptionField`).
    options: tuple[OptionField, ...] = ()
    #: Options -> the base URL the chat endpoint hangs off, for a provider whose endpoint
    #: is derived from them rather than typed; its ``base_url`` column is then ignored.
    options_base_url: Callable[[Mapping[str, str]], str] | None = None
    #: ``None`` = not offered in the catalog (a legacy alias kept for stored rows).
    catalog: CatalogEntry | None = None
    #: Prices are looked up in the first-party Anthropic table (``chat/pricing.py``).
    anthropic_rate_card: bool = False
    #: Signs in with the SERVER's own identity (ambient credentials), so every user of the
    #: deployment would spend the operator's account. Only an admin may configure or test it.
    requires_admin: bool = False

    def chat_url(self, base_url: str | None) -> str | None:
        """The chat endpoint for ``base_url``, or ``None`` when one cannot be derived."""
        if base_url and self.url_builder is not None:
            return self.url_builder(base_url)
        return self.default_chat_url

    def models_url(self, base_url: str | None) -> str | None:
        """The OpenAI-style models list beside the chat endpoint, or ``None`` if none exists."""
        chat = self.chat_url(base_url)
        suffix = "/chat/completions"
        if self.discovery is LLMModelDiscovery.OPENAI_MODELS and chat and chat.endswith(suffix):
            return f"{chat[: -len(suffix)]}/models"
        return None

    def callable_model_id(self, listed_id: str) -> str:
        """A model id as the chat endpoint takes it, given the id the models list showed."""
        return (
            listed_id.removeprefix(self.listed_model_prefix)
            if self.listed_model_prefix
            else listed_id
        )

    def auth_headers(self, api_key: str | None) -> dict[str, str]:
        """The auth (and attribution) headers for ``api_key``; none for a blank key."""
        if not api_key:
            return {}
        if self.auth is AuthScheme.BEARER:
            headers = {"Authorization": f"Bearer {api_key}"}
        elif self.auth is AuthScheme.X_API_KEY:
            headers = {"x-api-key": api_key, "anthropic-version": ANTHROPIC_VERSION}
        else:
            return {}
        if self.extra_headers is not None:
            headers.update(self.extra_headers())
        return headers


def _anthropic(provider: LLMProvider, catalog: CatalogEntry | None) -> ProviderSpec:
    """The first-party Anthropic Messages API (``anthropic`` and its legacy alias ``claude``)."""
    return ProviderSpec(
        provider=provider,
        default_chat_url="https://api.anthropic.com/v1/messages",
        url_builder=None,
        auth=AuthScheme.X_API_KEY,
        credential=LLMCredentialKind.API_KEY,
        requires_api_key=True,
        stream_dialect=StreamDialect.ANTHROPIC_SSE,
        accepts_stream_usage_option=False,
        discovery=LLMModelDiscovery.ANTHROPIC_MODELS,
        models_probe=ModelsProbe.RETRIEVE,
        connection_test=ConnectionTest.CHAT_PING,
        supports_custom_url=False,
        env_prefix="ANTHROPIC",
        catalog=catalog,
        anthropic_rate_card=True,
    )


_SPECS: tuple[ProviderSpec, ...] = (
    ProviderSpec(
        provider=LLMProvider.OPENAI,
        default_chat_url="https://api.openai.com/v1/chat/completions",
        url_builder=openai_chat_url,
        auth=AuthScheme.BEARER,
        credential=LLMCredentialKind.API_KEY,
        requires_api_key=True,
        stream_dialect=StreamDialect.OPENAI_SSE,
        accepts_stream_usage_option=True,
        discovery=LLMModelDiscovery.OPENAI_MODELS,
        models_probe=ModelsProbe.LIST,
        connection_test=ConnectionTest.MODELS_PROBE,
        supports_custom_url=True,
        env_prefix="OPENAI",
        payload_quirks=frozenset({PayloadQuirk.OPENAI_REASONING_MODELS}),
        catalog=CatalogEntry(
            default_model="gpt-4o-mini",
            default_base_url="https://api.openai.com/v1",
            max_context_length=128000,
            description="OpenAI's GPT models - reliable and well-supported",
            base_url_hint=LLMBaseUrlHint.CLOUD,
        ),
    ),
    ProviderSpec(
        provider=LLMProvider.VLLM,
        default_chat_url=None,
        url_builder=openai_chat_url,
        auth=AuthScheme.BEARER,
        credential=LLMCredentialKind.API_KEY,
        requires_api_key=False,
        stream_dialect=StreamDialect.OPENAI_SSE,
        accepts_stream_usage_option=True,
        discovery=LLMModelDiscovery.OPENAI_MODELS,
        models_probe=ModelsProbe.LIST,
        connection_test=ConnectionTest.MODELS_PROBE,
        supports_custom_url=True,
        env_prefix="VLLM",
        env_placeholder_models=frozenset({"gpt-oss"}),
        env_placeholder_urls=frozenset({"http://localhost:8012/v1"}),
        payload_quirks=frozenset({PayloadQuirk.VLLM_SAMPLING_AND_THINKING}),
        catalog=CatalogEntry(
            default_model="gpt-oss",
            default_base_url="http://localhost:8012/v1",
            max_context_length=32768,
            description="vLLM server for local or custom model deployment",
            base_url_hint=LLMBaseUrlHint.LOCAL,
        ),
    ),
    ProviderSpec(
        provider=LLMProvider.OLLAMA,
        default_chat_url="http://localhost:11434/api/chat",
        url_builder=ollama_chat_url,
        auth=AuthScheme.NONE,
        credential=LLMCredentialKind.NONE,
        requires_api_key=False,
        stream_dialect=StreamDialect.OLLAMA_NDJSON,
        accepts_stream_usage_option=False,
        discovery=LLMModelDiscovery.OLLAMA_TAGS,
        models_probe=ModelsProbe.LIST,
        connection_test=ConnectionTest.MODELS_PROBE,
        supports_custom_url=True,
        env_prefix="OLLAMA",
        catalog=CatalogEntry(
            default_model="llama3.2:latest",
            default_base_url="http://localhost:11434",
            max_context_length=128000,
            description="Ollama for local model deployment - uses native /api/chat endpoint",
            base_url_hint=LLMBaseUrlHint.LOCAL,
        ),
    ),
    _anthropic(
        LLMProvider.ANTHROPIC,
        CatalogEntry(
            # Same model as the server default (ANTHROPIC_MODEL_NAME, core/settings_providers.py).
            default_model="claude-haiku-4-5",
            default_base_url="https://api.anthropic.com/v1",
            max_context_length=200000,
            description="Anthropic's Claude models - excellent for analysis",
            base_url_hint=LLMBaseUrlHint.NONE,
        ),
    ),
    ProviderSpec(
        provider=LLMProvider.OPENROUTER,
        default_chat_url="https://openrouter.ai/api/v1/chat/completions",
        url_builder=openai_chat_url,
        auth=AuthScheme.BEARER,
        credential=LLMCredentialKind.API_KEY,
        requires_api_key=True,
        stream_dialect=StreamDialect.OPENAI_SSE,
        accepts_stream_usage_option=True,
        discovery=LLMModelDiscovery.OPENAI_MODELS,
        models_probe=ModelsProbe.LIST,
        connection_test=ConnectionTest.MODELS_PROBE,
        # The transport honours a configured base_url; the UI does not offer the field.
        supports_custom_url=False,
        env_prefix="OPENROUTER",
        extra_headers=_openrouter_headers,
        payload_quirks=frozenset({PayloadQuirk.OPENAI_REASONING_MODELS}),
        catalog=CatalogEntry(
            # Same model as OPENROUTER_MODEL_NAME; Claude Haiku 3.5 is retired.
            default_model="anthropic/claude-haiku-4.5",
            default_base_url="https://openrouter.ai/api/v1",
            max_context_length=200000,
            description="OpenRouter provides access to many model providers",
            base_url_hint=LLMBaseUrlHint.NONE,
        ),
    ),
    ProviderSpec(
        provider=LLMProvider.BEDROCK,
        # Not an HTTP endpoint: boto3 resolves it from the region. The value exists so the
        # endpoint map (connection-test message, logs) has something descriptive to show.
        default_chat_url="boto3 bedrock-runtime",
        url_builder=None,
        auth=AuthScheme.AWS_SDK,
        credential=LLMCredentialKind.AWS,
        requires_api_key=False,
        stream_dialect=StreamDialect.SDK,
        accepts_stream_usage_option=False,
        discovery=LLMModelDiscovery.NONE,
        models_probe=ModelsProbe.NONE,
        connection_test=ConnectionTest.SDK,
        supports_custom_url=False,
        # BEDROCK_MODEL_NAME / BEDROCK_REGION are read by services/bedrock_settings only.
        env_prefix=None,
        catalog=CatalogEntry(
            default_model=DEFAULT_BEDROCK_MODEL_ID,
            default_base_url=None,
            max_context_length=None,
            description=(
                "AWS Bedrock — Converse API access to Claude, Nova, Llama and Mistral "
                "models. Enter an AWS region and access key, or leave the key blank to use "
                "the server's own AWS credentials (an IAM role, profile or environment)."
            ),
            base_url_hint=LLMBaseUrlHint.NONE,
            suggested_regions=tuple(BEDROCK_REGIONS),
            suggested_models=tuple(BEDROCK_SUGGESTED_MODELS),
        ),
    ),
    ProviderSpec(
        provider=LLMProvider.GROQ,
        default_chat_url="https://api.groq.com/openai/v1/chat/completions",
        url_builder=openai_chat_url,
        auth=AuthScheme.BEARER,
        credential=LLMCredentialKind.API_KEY,
        requires_api_key=True,
        stream_dialect=StreamDialect.OPENAI_SSE,
        # Off until one live call confirms the usage chunk (plan section 8.1, 16.6); token
        # counts are estimated meanwhile.
        accepts_stream_usage_option=False,
        discovery=LLMModelDiscovery.OPENAI_MODELS,
        models_probe=ModelsProbe.LIST,
        connection_test=ConnectionTest.MODELS_PROBE,
        supports_custom_url=True,
        env_prefix="GROQ",
        # Groq's OpenAI compatibility page lists these as 400s (plus ``messages[].name``, which
        # no builder here sets, and ``n`` != 1, which none sends).
        rejected_params=frozenset({"logprobs", "logit_bias", "top_logprobs"}),
        catalog=CatalogEntry(
            # Groq production model, 131,072 context (https://console.groq.com/docs/models).
            default_model="openai/gpt-oss-120b",
            default_base_url="https://api.groq.com/openai/v1",
            max_context_length=131072,
            description="Groq - fast hosted open-weight models over an OpenAI-compatible API",
            base_url_hint=LLMBaseUrlHint.CLOUD,
            note_keys=("llm.note.groq.retention",),
        ),
    ),
    ProviderSpec(
        provider=LLMProvider.GEMINI,
        default_chat_url="https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        url_builder=append_chat_completions,
        auth=AuthScheme.BEARER,
        credential=LLMCredentialKind.API_KEY,
        requires_api_key=True,
        stream_dialect=StreamDialect.OPENAI_SSE,
        # An official sample sends stream_options, but no page promises the usage chunk; off
        # until one live call shows it (plan section 8.2, 16.6).
        accepts_stream_usage_option=False,
        discovery=LLMModelDiscovery.OPENAI_MODELS,
        models_probe=ModelsProbe.LIST,
        connection_test=ConnectionTest.MODELS_PROBE,
        supports_custom_url=True,
        env_prefix="GEMINI",
        # The compatibility page documents no penalty or logprobs support, and AI Studio has
        # answered 400 to them; never sent, dropped if a shared change ever adds one.
        rejected_params=frozenset({"logprobs", "frequency_penalty", "presence_penalty"}),
        listed_model_prefix="models/",
        catalog=CatalogEntry(
            # Stable on https://aistudio.google.com/docs/models; Gemini 4 carries no stability
            # badge there. 1M-token context for the Gemini 4 and 3.x Flash families.
            default_model="gemini-3.8-flash",
            default_base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
            max_context_length=1048576,
            description=(
                "Google Gemini through the Gemini API's OpenAI-compatible endpoint. "
                "Use a paid key: the free tier lets Google train on your prompts."
            ),
            base_url_hint=LLMBaseUrlHint.CLOUD,
            note_keys=("llm.note.gemini.paidKey",),
        ),
    ),
    ProviderSpec(
        provider=LLMProvider.VERTEX,
        default_chat_url=None,
        url_builder=append_chat_completions,
        auth=AuthScheme.GCP_ADC,
        credential=LLMCredentialKind.GCP_ADC,
        requires_api_key=False,
        stream_dialect=StreamDialect.OPENAI_SSE,
        # Vertex lists no stream_options and ignores unsupported parameters, so no usage chunk
        # is expected; token counts are estimates and the docs say so (plan section 8.3).
        accepts_stream_usage_option=False,
        # The OpenAI-compatible path documents no models list.
        discovery=LLMModelDiscovery.NONE,
        models_probe=ModelsProbe.NONE,
        # A real one-token generation: it proves the server's IAM identity may invoke the
        # model, which a list cannot.
        connection_test=ConnectionTest.CHAT_PING,
        supports_custom_url=False,
        requires_admin=True,
        env_prefix="VERTEX",
        options=(
            OptionField(
                name="project_id",
                label_key="llm.option.vertex.projectId",
                help_key="llm.option.vertex.projectIdHelp",
                # A Google Cloud project id: 6-30 chars, lowercase letters, digits, hyphens,
                # starting with a letter, not ending in a hyphen.
                pattern=r"[a-z][a-z0-9-]{4,28}[a-z0-9]",
                env_setting="VERTEX_PROJECT_ID",
            ),
            OptionField(
                name="region",
                label_key="llm.option.vertex.region",
                help_key="llm.option.vertex.regionHelp",
                pattern=r"global|[a-z]+-[a-z]+[0-9]+",
                required=False,
                default="global",
                suggested=(
                    "global",
                    "us-central1",
                    "us-east4",
                    "europe-west1",
                    "europe-west4",
                    "asia-northeast1",
                    "asia-southeast1",
                ),
                env_setting="VERTEX_REGION",
            ),
        ),
        options_base_url=_vertex_base_url,
        catalog=CatalogEntry(
            # GA on https://docs.cloud.google.com/vertex-ai/generative-ai/docs/models; the
            # OpenAI-compatible endpoint takes the publisher-prefixed id.
            default_model="google/gemini-3.8-flash",
            default_base_url=None,
            max_context_length=1048576,
            description=(
                "Google Vertex AI (Gemini) through its OpenAI-compatible endpoint. Signs in "
                "with this server's own Google Cloud credentials; no API key."
            ),
            base_url_hint=LLMBaseUrlHint.NONE,
            suggested_regions=(
                "global",
                "us-central1",
                "us-east4",
                "europe-west1",
                "europe-west4",
                "asia-northeast1",
                "asia-southeast1",
            ),
            note_keys=("llm.note.vertex.credentials",),
        ),
    ),
    ProviderSpec(
        provider=LLMProvider.TINFOIL,
        default_chat_url="https://inference.tinfoil.sh/v1/chat/completions",
        url_builder=openai_chat_url,
        auth=AuthScheme.BEARER,
        credential=LLMCredentialKind.API_KEY,
        requires_api_key=True,
        stream_dialect=StreamDialect.OPENAI_SSE,
        # Off until one live call shows the usage chunk (plan section 8.4, 16.6).
        accepts_stream_usage_option=False,
        # GET /v1/models is public; each entry carries a ``type`` and discovery keeps ``chat``.
        discovery=LLMModelDiscovery.OPENAI_MODELS,
        models_probe=ModelsProbe.LIST,
        connection_test=ConnectionTest.MODELS_PROBE,
        # So an operator can point it at the local Tinfoil proxy (http://127.0.0.1:3301/v1),
        # which does the connection-time attestation this server does not. It stays REMOTE
        # either way: the provider name decides, never the address (plan section 6.1, R1).
        supports_custom_url=True,
        env_prefix="TINFOIL",
        catalog=CatalogEntry(
            # A US-lab open-weight model with 131,072 context on https://inference.tinfoil.sh/v1/models.
            default_model="gpt-oss-120b",
            default_base_url="https://inference.tinfoil.sh/v1",
            max_context_length=131072,
            description=(
                "Tinfoil - open-weight models inside confidential-computing enclaves. "
                "This server does not verify the enclave attestation."
            ),
            base_url_hint=LLMBaseUrlHint.CLOUD,
            note_keys=("llm.note.tinfoil.attestation",),
        ),
    ),
    ProviderSpec(
        provider=LLMProvider.CUSTOM,
        default_chat_url=None,
        url_builder=openai_chat_url,
        auth=AuthScheme.BEARER,
        credential=LLMCredentialKind.API_KEY,
        # May front an unauthenticated gateway.
        requires_api_key=False,
        stream_dialect=StreamDialect.OPENAI_SSE,
        accepts_stream_usage_option=False,
        discovery=LLMModelDiscovery.OPENAI_MODELS,
        models_probe=ModelsProbe.LIST,
        connection_test=ConnectionTest.MODELS_PROBE,
        supports_custom_url=True,
        env_prefix=None,
        # Issue #839: the admin UI's provider picker renders from this catalog; custom was
        # implemented end to end but unlisted, so unreachable from the UI built for it.
        catalog=CatalogEntry(
            default_model="",
            default_base_url=None,
            max_context_length=None,
            description=(
                "Any OpenAI-compatible endpoint not covered above — point it at a "
                "self-hosted or third-party server by base URL and model name."
            ),
            base_url_hint=LLMBaseUrlHint.LOCAL,
        ),
    ),
    # Legacy alias kept for stored rows; not offered in the catalog.
    _anthropic(LLMProvider.CLAUDE, None),
)

#: Provider -> spec, read-only. Every :class:`LLMProvider` member has exactly one entry.
PROVIDERS: Mapping[LLMProvider, ProviderSpec] = MappingProxyType({s.provider: s for s in _SPECS})


def spec(provider: LLMProvider | str) -> ProviderSpec:
    """The spec for ``provider`` (a member or its value).

    Raises:
        ValueError: ``provider`` is not an :class:`LLMProvider` value.
    """
    return PROVIDERS[LLMProvider(provider)]


def find_spec(provider: object) -> ProviderSpec | None:
    """The spec for a stored or wire provider string, or ``None`` when it names none."""
    try:
        return PROVIDERS[LLMProvider(str(provider))]
    except ValueError:
        return None


def env_model_name(provider: object) -> str:
    """The system-fallback model for ``provider`` (``<PREFIX>_MODEL_NAME``), or ``""``.

    ``""`` when the provider has no environment fallback (custom, Bedrock, an unknown
    string) or the setting is blank. Read lazily so the registry stays importable without
    the settings object.
    """
    found = find_spec(provider)
    if found is None or found.env_prefix is None:
        return ""
    from app.core.config import settings

    return str(getattr(settings, f"{found.env_prefix}_MODEL_NAME", "") or "")


def validate_options(
    provider: LLMProvider | str, raw: Mapping[str, object] | None
) -> dict[str, str] | None:
    """The provider's options, normalised (blanks dropped, defaults applied) and checked.

    Raises:
        ValueError: An unknown or malformed option, a missing required one, or options given
            to a provider that takes none. The message never echoes a value.
    """
    fields = spec(provider).options
    if not fields:
        if raw:
            raise ValueError(f"{LLMProvider(provider).value} takes no provider options")
        return None
    given = {
        str(k): str(v).strip() for k, v in (raw or {}).items() if v is not None and str(v).strip()
    }
    unknown = sorted(set(given) - {f.name for f in fields})
    if unknown:
        raise ValueError(f"unknown provider option: {', '.join(unknown)}")
    out: dict[str, str] = {}
    for option in fields:
        value = given.get(option.name) or option.default
        if not value:
            if option.required:
                raise ValueError(f"{option.name} is required")
            continue
        if not re.fullmatch(option.pattern, value):
            raise ValueError(f"{option.name} is not valid")
        out[option.name] = value
    return out


def effective_base_url(
    provider: LLMProvider | str, base_url: str | None, options: Mapping[str, object] | None
) -> str | None:
    """The base URL a service is built with: derived from ``options`` where the spec says so.

    A provider with ``options_base_url`` ignores the stored ``base_url`` entirely (so a
    caller-supplied one cannot redirect it); incomplete or invalid options give ``None``,
    which the service constructor refuses as an unusable configuration.
    """
    found = find_spec(provider)
    if found is None or found.options_base_url is None:
        return base_url
    try:
        valid = validate_options(found.provider, options)
    except ValueError:
        return None
    return found.options_base_url(valid or {})


def env_options(provider: LLMProvider | str) -> dict[str, str]:
    """The options the environment fills for the system-selected ``provider`` (blanks kept out)."""
    from app.core.config import settings

    values = {
        f.name: str(getattr(settings, f.env_setting) or "")
        for f in spec(provider).options
        if f.env_setting
    }
    return {k: v for k, v in values.items() if v}


def uses_adc_credentials(provider: object) -> bool:
    """Whether ``provider`` signs in with the server's Google Application Default Credentials."""
    found = find_spec(provider)
    return found is not None and found.credential is LLMCredentialKind.GCP_ADC


def requires_admin(provider: object) -> bool:
    """Whether configuring or testing ``provider`` is restricted to admins (server identity)."""
    found = find_spec(provider)
    return found is not None and found.requires_admin


def providers_where(predicate: Callable[[ProviderSpec], bool]) -> frozenset[LLMProvider]:
    """The providers whose spec satisfies ``predicate`` (for derived membership views)."""
    return frozenset(p for p, s in PROVIDERS.items() if predicate(s))


def uses_aws_credentials(provider: object) -> bool:
    """Whether a stored row for ``provider`` keeps an AWS credentials blob in ``api_key``."""
    found = find_spec(provider)
    return found is not None and found.credential is LLMCredentialKind.AWS
