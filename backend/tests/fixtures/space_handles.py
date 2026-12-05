"""Stand-ins for a tenant's resolved vector space (#978 SM-B).

Unit tests of a query plane hand it a ``SpaceHandle`` instead of resolving one from Postgres and
the cluster. :func:`original_space` is the handle every pre-spaces install has: the historical
aliases, one provider.
"""

from __future__ import annotations

from typing import Any

from app.services.search.space_routing import SpaceHandle

ORIGINAL_READ_ALIAS = "transcript_search"
ORIGINAL_WRITE_ALIAS = "transcript_chunks"


def original_space(
    provider: Any | None = None,
    *,
    organization_id: int | None = None,
    mismatch: str | None = None,
    generation: int = 0,
) -> SpaceHandle:
    """A handle on the original index family, embedding with ``provider``.

    ``provider=None`` is a space with no usable provider (keyword search only).
    """
    return SpaceHandle(
        organization_id=organization_id,
        space_key="default",
        family=None,
        read_alias=ORIGINAL_READ_ALIAS,
        write_alias=ORIGINAL_WRITE_ALIAS,
        declared_spec=None,
        provider=provider,
        generation=generation,
        health_key="default",
        mismatch=mismatch,
    )


def named_space(
    space_key: str,
    provider: Any | None,
    *,
    organization_id: int | None = None,
    mismatch: str | None = None,
) -> SpaceHandle:
    """A handle on a named family (``transcript_search__<space_key>``)."""
    return SpaceHandle(
        organization_id=organization_id,
        space_key=space_key,
        family=space_key,
        read_alias=f"{ORIGINAL_READ_ALIAS}__{space_key}",
        write_alias=f"{ORIGINAL_WRITE_ALIAS}__{space_key}",
        declared_spec=None,
        provider=provider,
        generation=0,
        health_key=space_key,
        mismatch=mismatch,
    )


class ServerSideProvider:
    """The ``opensearch`` provider's shape: vectors are made inside OpenSearch."""

    server_side = True
    spec = None


def install_two_tenant_world(monkeypatch: Any, *, real_dimensions: bool = False) -> Any:
    """Org 1 on MiniLM (the original family), org 2 on mpnet (a named family).

    Installs tenant rows, the original family's identity and a provider factory; every
    provider embeds to a vector that names its model, so a test can see WHICH model embedded
    a query. ``real_dimensions`` makes them as wide as their space's index (384 and 768) for a
    test against a real cluster, else they are 3 and 2 wide. Returns a namespace with ``rows``, ``providers`` (by model) and the two keys.
    """
    import uuid
    from dataclasses import asdict
    from types import SimpleNamespace

    from app.services.embeddings import registry
    from app.services.embeddings.space import identity_for
    from app.services.embeddings.types import EmbeddingSpec
    from app.services.search import space_routing
    from app.services.search.space_queries import TenantSpace

    minilm = EmbeddingSpec(
        "sentence-transformers/all-MiniLM-L6-v2", None, 384, 128, "cosinesimil", "remote"
    )
    mpnet = EmbeddingSpec(
        "sentence-transformers/all-mpnet-base-v2", None, 768, 128, "cosinesimil", "remote"
    )

    class _Embedder:
        server_side = False

        def __init__(self, spec: EmbeddingSpec, vector: list[float]) -> None:
            self.spec = spec
            self.vector = vector
            self.queries: list[str] = []

        def embed_query(self, text: str) -> list[float]:
            self.queries.append(text)
            return self.vector

        def embed_documents(self, texts: Any) -> list[list[float]]:
            return [self.vector for _ in texts]

    providers = {
        minilm.model: _Embedder(minilm, [0.1] * 384 if real_dimensions else [0.1, 0.2, 0.3]),
        mpnet.model: _Embedder(mpnet, [9.0] * 768 if real_dimensions else [9.0, 9.0]),
    }

    def row(org: int | None, spec: EmbeddingSpec) -> TenantSpace:
        identity = identity_for(spec)
        block = {**asdict(spec), **identity.meta_keys()}
        return TenantSpace(org, True, 1, uuid.uuid4(), identity.space_key(), block, None, 0)

    rows = {None: row(None, minilm), 1: row(1, minilm), 2: row(2, mpnet)}
    monkeypatch.setattr(space_routing, "resolve_tenant_space", lambda org: rows.get(org))
    monkeypatch.setattr(space_routing, "original_family_identity", lambda: identity_for(minilm))
    monkeypatch.setattr(
        space_routing.factory, "get_embedding_provider", lambda: providers[minilm.model]
    )
    monkeypatch.setattr(
        space_routing.factory, "provider_for_spec", lambda spec: providers[spec.model]
    )
    monkeypatch.setattr(
        "app.services.search.indexing.vectors.get_embedding_provider",
        lambda: providers[minilm.model],
    )
    monkeypatch.setattr(space_routing.settings, "SEARCH_EMBEDDING_PROVIDER", "remote")
    monkeypatch.setattr(registry, "mismatched_spaces", dict)
    return SimpleNamespace(
        rows=rows,
        providers=providers,
        mpnet_key=identity_for(mpnet).space_key(),
        minilm_key=identity_for(minilm).space_key(),
    )
