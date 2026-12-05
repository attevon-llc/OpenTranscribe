"""Build the configured embedding provider, and decide which one is ACTIVE (#1232).

``configured_provider()`` is what ``SEARCH_EMBEDDING_PROVIDER`` asks for.
``get_embedding_provider()`` is what callers use: the configured app provider only once the
startup parity check has accepted it (``parity.py``), else the ``opensearch`` provider, i.e.
today's behaviour. That is the plan's "refuse: stay in the current mode" — an app provider
whose vectors do not match the live index never writes into it or queries it.
"""

from __future__ import annotations

import logging
import threading

from app.core.config import settings
from app.core.embedding_models import OPENSEARCH_EMBEDDING_MODELS
from app.services.ingest_artifacts.sizing import EMBEDDING_MAX_WORDPIECES

from . import parity_state
from .base import EmbeddingProvider
from .egress import assert_endpoints_allowed
from .opensearch_adapter import OpenSearchEmbeddingProvider
from .remote_adapter import RemoteEmbeddingProvider
from .remote_adapter import parse_urls
from .types import PROVIDER_OPENSEARCH
from .types import PROVIDER_REMOTE
from .types import SPACE_TYPE
from .types import EmbeddingSpec

logger = logging.getLogger(__name__)

_CATALOG_PREFIX = "huggingface/"

_lock = threading.Lock()
_configured: EmbeddingProvider | None = None
_configured_generation: int | None = None
_fallback: EmbeddingProvider | None = None
_by_spec: dict[EmbeddingSpec, EmbeddingProvider] = {}


def hf_repo_id(catalog_name: str) -> str:
    """``huggingface/sentence-transformers/x`` (ML Commons catalog) -> ``sentence-transformers/x``."""
    return catalog_name.removeprefix(_CATALOG_PREFIX)


def spec_for(catalog_name: str, provider: str) -> EmbeddingSpec:
    """The vector space a catalog model defines under ``provider``.

    The window is the MEASURED 128 tokens the catalog model embeds in OpenSearch
    (``ingest_artifacts/sizing.py``), for every provider, so their vectors agree.
    """
    info = OPENSEARCH_EMBEDDING_MODELS.get(catalog_name)
    if info is None:
        raise ValueError(f"Unknown embedding model: {catalog_name}")
    return EmbeddingSpec(
        model=hf_repo_id(catalog_name),
        revision=None,
        dimension=info["dimension"],
        window_tokens=EMBEDDING_MAX_WORDPIECES,
        space_type=SPACE_TYPE,
        provider=provider,
    )


def active_catalog_model() -> str:
    """The DB-backed model choice (``search.embedding_model``)."""
    from app.services.search.settings_service import get_search_embedding_model

    return get_search_embedding_model()


def build_provider(name: str, spec: EmbeddingSpec) -> EmbeddingProvider:
    """Construct one adapter. ``remote`` refuses a non-local URL here (fail closed).

    Raises:
        EmbeddingEgressRefusedError: A remote URL is public and egress is not allowed.
        ValueError: ``remote`` with no URL configured.
    """
    if name == PROVIDER_REMOTE:
        urls = parse_urls(settings.SEARCH_EMBEDDING_REMOTE_URLS)
        if not urls:
            raise ValueError("SEARCH_EMBEDDING_PROVIDER=remote needs SEARCH_EMBEDDING_REMOTE_URLS")
        assert_endpoints_allowed(urls, allow_remote=settings.SEARCH_EMBEDDING_ALLOW_REMOTE_EGRESS)
        return RemoteEmbeddingProvider(spec, urls, settings.SEARCH_EMBEDDING_REMOTE_API_KEY)
    return OpenSearchEmbeddingProvider(spec)


def opensearch_provider() -> EmbeddingProvider:
    """The ML Commons provider for the active model (the default, and the fallback)."""
    global _fallback
    with _lock:
        if _fallback is None:
            _fallback = OpenSearchEmbeddingProvider()
        return _fallback


def _chunk_index_generation() -> int | None:
    """The chunk-index swap counter (#1232 Lane A); a change means the active model moved."""
    from app.services.search.chunk_index_topology import current_generation

    return current_generation()


def configured_provider() -> EmbeddingProvider:
    """The provider ``SEARCH_EMBEDDING_PROVIDER`` names, for the active model.

    Rebuilt when the chunk-index generation moves: a swap in another process changes the
    active model, and this process must embed queries in the space the live index holds.
    """
    global _configured, _configured_generation
    name = settings.SEARCH_EMBEDDING_PROVIDER
    if name == PROVIDER_OPENSEARCH:
        return opensearch_provider()
    generation = _chunk_index_generation()
    with _lock:
        if _configured is None or generation != _configured_generation:
            _configured = build_provider(name, spec_for(active_catalog_model(), name))
            _configured_generation = generation
        return _configured


def provider_for_spec(spec: EmbeddingSpec) -> EmbeddingProvider:
    """A provider that embeds in ``spec``'s space: the active one when they agree.

    A rebuild writes a new index in a space the live provider does not produce; this builds
    (and caches per spec) the provider for it. Under ``opensearch`` the vectors come from the
    target's own ingest pipeline, so the provider is only used for ``server_side``.
    """
    active = get_embedding_provider()
    if active.spec == spec:
        return active
    with _lock:
        provider = _by_spec.get(spec)
        if provider is None:
            provider = (
                OpenSearchEmbeddingProvider(spec)
                if spec.provider == PROVIDER_OPENSEARCH
                else build_provider(spec.provider, spec)
            )
            _by_spec[spec] = provider
        return provider


def get_embedding_provider() -> EmbeddingProvider:
    """The provider to embed with NOW: the configured one once parity accepted it."""
    if settings.SEARCH_EMBEDDING_PROVIDER == PROVIDER_OPENSEARCH:
        return opensearch_provider()
    provider = configured_provider()
    if parity_state.accepted(provider.spec):
        return provider
    return opensearch_provider()


def reset_embedding_provider() -> None:
    """Drop cached providers (after a model switch or a settings change)."""
    global _configured, _fallback
    with _lock:
        _configured = None
        _fallback = None
        _by_spec.clear()
    parity_state.reset_cache()
