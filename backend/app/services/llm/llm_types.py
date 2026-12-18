"""Provider enum, request/response dataclasses and the contract every ``LLMService`` mixin may assume.

The mixins (``llm_payloads``, ``llm_chunking``, ``llm_summarization``, ``llm_json_extract``,
``llm_speaker_id``, ``llm_health``) are mixed into :class:`~app.services.llm_service.LLMService`,
which sets the :class:`LLMHost` attributes in ``__init__`` and owns the transport methods.
Declaring them lets the type checker verify each mixin against the same contract; nothing in
``LLMHost`` exists at runtime beyond the annotations.
"""

from __future__ import annotations

import threading
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from dataclasses import field
from typing import TYPE_CHECKING
from typing import Any
from typing import NamedTuple
from typing import Protocol

from app.core.enums import LLMProvider
from app.core.enums import LLMTestReason
from app.core.llm_providers import StreamDialect
from app.core.llm_providers import providers_where
from app.services.llm.bedrock_settings import BedrockConnection

if TYPE_CHECKING:
    from app.services.llm.llm_stream import LLMStreamEvent


class ConnectionCheck(NamedTuple):
    """What "Test connection" learned: the verdict, an English sentence and the failure class.

    ``reason`` is ``None`` on success. The sentence is shown as-is only as a fallback; the UI
    maps ``reason`` to its own localized text.
    """

    success: bool
    message: str
    reason: LLMTestReason | None = None


#: Providers that cannot authenticate without an API key, so a blank one is refused locally
#: rather than sent as `Authorization: Bearer ` for the remote to reject. Derived from the
#: registry (``ProviderSpec.requires_api_key``); add a provider there, never here.
PROVIDERS_REQUIRING_API_KEY: frozenset[LLMProvider] = providers_where(lambda s: s.requires_api_key)


#: Providers reached through a vendor SDK rather than an HTTP endpoint we POST to. They skip
#: the endpoint-map validation and the shared requests.Session machinery. Derived from the
#: registry (``StreamDialect.SDK``).
SDK_PROVIDERS: frozenset[LLMProvider] = providers_where(
    lambda s: s.stream_dialect is StreamDialect.SDK
)


@dataclass
class LLMResponse:
    """Standardized response from LLM."""

    content: str
    usage_tokens: int | None = None
    finish_reason: str | None = None
    model: str | None = None
    provider: str | None = None


@dataclass
class LLMConfig:
    """Configuration for LLM provider."""

    provider: LLMProvider
    model: str
    api_key: str | None = None
    base_url: str | None = None
    max_tokens: int = 8192  # User-configured context window
    temperature: float = 0.3
    response_tokens: int = 4000  # Max tokens for response
    #: Bedrock only: the configuration's own region and AWS credentials (None = the server's
    #: region and credential chain). Secrets are excluded from repr.
    bedrock: BedrockConnection | None = field(default=None, repr=False)
    #: ``user_llm_settings.id`` of the stored connection this config was built from (set by the
    #: per-user factories); ``None`` for the system (environment) provider. Usage events and the
    #: connection's recorded health are keyed by it.
    config_id: int | None = None


class SupportsChatCompletion(Protocol):
    """The one call a non-streaming chat enhancement (rewrite, planner, condense) makes.

    ``LLMService`` satisfies it; so does any stand-in that implements ``chat_completion``.
    """

    def chat_completion(self, messages: list[dict[str, str]], **kwargs: Any) -> LLMResponse:
        """Run a chat completion and return the full response."""


class _NamedValue(Protocol):
    @property
    def value(self) -> str: ...


class ChatLLMConfig(Protocol):
    """The slice of ``LLMConfig`` the chat pipeline reads (audit rows, locality check)."""

    @property
    def provider(self) -> _NamedValue:
        """Return the provider."""

    @property
    def model(self) -> str:
        """Return the model name."""


class TurnAccountingLLM(Protocol):
    """What persisting a finished turn reads of its model: audit identity and token estimates."""

    @property
    def config(self) -> ChatLLMConfig:
        """Return the chat configuration."""

    def estimate_tokens(self, text: str) -> int:
        """Estimate the token count of ``text``."""


class ChatPrepLLM(TurnAccountingLLM, SupportsChatCompletion, Protocol):
    """What preparing a turn (rewrite, plan, enrichment, locality check) calls on its model."""


class ChatLLM(ChatPrepLLM, Protocol):
    """What a whole chat turn needs of its model: budget attributes and streaming.

    ``LLMService`` satisfies it; so does any stand-in that implements these members.
    """

    @property
    def user_context_window(self) -> int:
        """Return the context window available for the user prompt."""

    @property
    def response_tokens(self) -> int:
        """Return the tokens reserved for the response."""

    def chat_completion_stream(
        self,
        messages: list[dict[str, str]],
        cancel_event: threading.Event | None = None,
        **kwargs: Any,
    ) -> AsyncGenerator[LLMStreamEvent, None]:
        """Run a chat completion and yield stream events."""


class LLMHost:
    """Contract a mixin may assume of the ``LLMService`` it is mixed into."""

    config: LLMConfig
    user_context_window: int
    response_tokens: int
    endpoints: dict[LLMProvider, str | None]

    if TYPE_CHECKING:

        def chat_completion(self, messages: list[dict[str, str]], **kwargs: Any) -> LLMResponse:
            """Run a chat completion and return the full response."""

        def _get_headers(self) -> dict[str, str]: ...
