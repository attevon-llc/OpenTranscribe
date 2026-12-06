"""Where the ``remote`` embedding provider calls, and with which bearer token (RF-R4, FD-7).

The default search embedder is the engine's OpenAI-compatible ``POST /v1/embeddings`` (with
TEI's ``GET /info``), served on the same HTTP listener the workers already reach through
``DIAR_NATIVE_URL``. So ``remote`` with nothing configured means the engine:

* URLs: ``SEARCH_EMBEDDING_REMOTE_URLS`` when set (an operator's own server, e.g. HF
  text-embeddings-inference, which stays a supported choice), else the engine's base URL;
* key: ``SEARCH_EMBEDDING_REMOTE_API_KEY`` when set, else the engine's internal secret, but only
  when every URL IS the engine's. The secret is read from its mounted file
  (``engine_client.http_auth``) and never sent to a server the operator named.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.core.config import settings
from app.core.env import env_str
from app.engine_client.http_auth import EngineSecretError
from app.engine_client.http_auth import engine_secret

from .remote_adapter import parse_urls

#: The engine's HTTP listener inside the compose network (the same default as the gRPC client).
ENGINE_DEFAULT_URL = "http://ot-engine:8710"


@dataclass(frozen=True)
class RemoteEndpoints:
    """The base URLs the remote provider asks, and the bearer token it sends (``""`` = none)."""

    urls: tuple[str, ...]
    api_key: str


def engine_base_url() -> str:
    """The engine's HTTP base URL (``DIAR_NATIVE_URL``), without a trailing slash."""
    return env_str("DIAR_NATIVE_URL", ENGINE_DEFAULT_URL).strip().rstrip("/")


def remote_endpoints() -> RemoteEndpoints:
    """Resolve the URLs and key the remote provider uses now.

    Raises:
        ValueError: The engine secret file is named but unusable (the message never carries
            the path or the content).
    """
    engine = engine_base_url()
    urls = tuple(parse_urls(settings.SEARCH_EMBEDDING_REMOTE_URLS)) or (engine,)
    key = settings.SEARCH_EMBEDDING_REMOTE_API_KEY
    if key or any(url != engine for url in urls):
        return RemoteEndpoints(urls, key)
    try:
        return RemoteEndpoints(urls, engine_secret() or "")
    except EngineSecretError:
        raise ValueError(
            "the engine secret file cannot be used for the embedding endpoint"
        ) from None
