"""Refuse to send unredacted transcript text to an endpoint that is not ours (#1232, D6).

Embedding runs on the UNREDACTED ``embedding_text``, so a remote embedding server is a
data-egress event exactly like a remote LLM. The address classification is the chat egress
rule's (``redaction.llm_guard.is_local_provider`` with a ``custom`` provider): loopback,
RFC1918, link-local, IPv6 ULA, or an unresolvable dot-free compose service name. Ambiguity
fails closed. ``SEARCH_EMBEDDING_ALLOW_REMOTE_EGRESS`` is the operator's explicit override.
"""

from __future__ import annotations

from collections.abc import Iterable
from types import SimpleNamespace
from urllib.parse import urlsplit

from app.core.exceptions import SearchIndexError
from app.services.redaction.llm_guard import is_local_provider


class EmbeddingEgressRefusedError(SearchIndexError):
    """A configured embedding endpoint is not on this deployment's network."""


def _redacted(url: str) -> str:
    """The URL without credentials, for an error message."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "<unparseable url>"
    host = parts.hostname or ""
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{host}{port}{parts.path}" if host else "<unparseable url>"


def endpoint_is_local(url: str) -> bool:
    """Whether ``url`` reaches a host that can only be ours (fails closed)."""
    return is_local_provider(SimpleNamespace(provider="custom", base_url=url))


def assert_endpoints_allowed(urls: Iterable[str], *, allow_remote: bool) -> None:
    """Raise unless every URL is local or the operator allowed remote egress.

    Args:
        urls: Configured embedding endpoints.
        allow_remote: ``SEARCH_EMBEDDING_ALLOW_REMOTE_EGRESS``.

    Raises:
        EmbeddingEgressRefusedError: A URL is public or unparseable and remote egress is off.
    """
    if allow_remote:
        return
    refused = [_redacted(u) for u in urls if not endpoint_is_local(u)]
    if refused:
        raise EmbeddingEgressRefusedError(
            "Refusing to send unredacted transcript text to a non-local embedding endpoint: "
            f"{', '.join(refused)}. Use a server on this deployment's network, or set "
            "SEARCH_EMBEDDING_ALLOW_REMOTE_EGRESS=true to allow it explicitly."
        )
