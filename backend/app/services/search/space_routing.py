"""Which vector space a tenant reads and writes, as one value every chunk-plane caller takes (#978 SM-B).

``docs/design/v080_search_phase2_plan.md`` section 10.7. :func:`resolve` turns a tenant (an
organization id, ``None`` for the personal scope) into a :class:`SpaceHandle`: the aliases of
the tenant's index family, the model that embeds in that space, and the verdict of the space's
served-model check. A query embeds with ``handle.provider`` and targets ``handle.read_alias``,
so the vectors it compares were made by the same model that made the stored ones; an indexer
writes to ``handle.write_alias`` and stamps ``handle.stamp``.

Two layers keep this off the hot path: the tenant's row is cached per process behind a Redis
generation counter (``tenant_space_cache``), and the original family's identity is cached per
chunk-index generation (``topology.current_generation``). Neither is read from Postgres or
OpenSearch per request.

**The original family.** Every install has one index family under the historical names
(``transcript_search`` / ``transcript_chunks``). The personal row of v476 was seeded from the
model that family holds, so a tenant whose space is the family's own identity routes to it
(``family is None``, the aliases unchanged). Any other space is a named family
(``transcript_search__<space>``). Its documents carry ``embedding_space = <space_key>``; the
original family's carry :data:`DEFAULT_EMBEDDING_SPACE`, the value every document written
before this module already holds, so a family never reads as a mixed space.

**Never the wrong model.** A space whose served model failed its check
(``registry.mismatched_spaces``), or that no configured server can embed, has no usable
provider: :attr:`SpaceHandle.semantic_available` is False and the caller answers BM25 only.
A handle never falls back to another space's provider.
"""

from __future__ import annotations

import functools
import inspect
import logging
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from dataclasses import replace
from typing import Any

from opensearchpy.exceptions import OpenSearchException

from app.core.config import settings
from app.services.embeddings import factory
from app.services.embeddings import registry
from app.services.embeddings.base import EmbeddingProvider
from app.services.embeddings.egress import EmbeddingEgressRefusedError
from app.services.embeddings.space import SpaceIdentity
from app.services.embeddings.space import identity_from_meta
from app.services.embeddings.types import PROVIDER_REMOTE
from app.services.embeddings.types import EmbeddingSpec
from app.services.search import chunk_index_topology as topology
from app.services.search.embedding_space import DEFAULT_EMBEDDING_SPACE
from app.services.search.space_queries import TenantSpace
from app.services.search.tenant_space_cache import resolve_tenant_space

logger = logging.getLogger(__name__)

REASON_NO_SPEC = "no_spec"
REASON_NO_PROVIDER = "no_provider"


@dataclass(frozen=True)
class SpaceHandle:
    """A tenant's vector space, resolved: where to read, where to write, who embeds.

    Attributes:
        organization_id: The tenant (``None`` = personal scope).
        space_key: The tenant's space in ``search_embedding_space`` (``default`` when the tenant
            table has no rows yet).
        family: ``None`` for the original index family, else the named family's space key.
        read_alias: The alias every search, count, aggregation and kNN read uses.
        write_alias: The alias bulk writes go through (live index only).
        declared_spec: What the tenant's space row says its vectors are made with; ``None``
            when the tenant table has no row, and :attr:`spec` then asks the provider.
        provider: The embedder for this space, or ``None`` when none can produce its vectors.
        generation: The tenant row's flip token; a change means the tenant moved space.
        health_key: The key the space's served-model check is published under.
        mismatch: Why the space's semantic leg is disabled (a failed served-model check, or no
            usable provider), else ``None``.
    """

    organization_id: int | None
    space_key: str
    family: str | None
    read_alias: str
    write_alias: str
    declared_spec: EmbeddingSpec | None
    provider: EmbeddingProvider | None
    generation: int
    health_key: str
    mismatch: str | None = None

    @property
    def spec(self) -> EmbeddingSpec:
        """What the space's vectors are made with (read lazily when the row declares none)."""
        if self.declared_spec is not None:
            return self.declared_spec
        if self.provider is None:
            raise LookupError(f"space {self.space_key} declares no spec and has no provider")
        return self.provider.spec

    @property
    def semantic_available(self) -> bool:
        """Whether a query may be embedded for this space at all."""
        return self.provider is not None and self.mismatch is None

    @property
    def stamp(self) -> str:
        """The ``embedding_space`` value of every document written into this family."""
        return DEFAULT_EMBEDDING_SPACE if self.family is None else self.family

    @property
    def server_side(self) -> bool:
        """Vectors are made inside OpenSearch (the ML Commons ``neural`` clause)."""
        return self.provider is not None and self.provider.server_side


_lock = threading.Lock()
_original_cache: dict[int, SpaceIdentity | None] = {}


def original_family_identity() -> SpaceIdentity | None:
    """The identity the original family's live index recorded, cached per chunk generation.

    ``None`` when the index records none (created before SM-A) or does not exist. Raises
    nothing for an unreachable cluster: that reads as unknown and is not cached.
    """
    generation = topology.current_generation()
    if generation is not None:
        with _lock:
            if generation in _original_cache:
                return _original_cache[generation]
    try:
        index = topology.live_index()
        identity = identity_from_meta(topology.index_meta(index)) if index else None
    except OpenSearchException:
        logger.warning("Could not read the original chunk family's identity", exc_info=True)
        return None
    if generation is not None:
        with _lock:
            _original_cache.clear()
            _original_cache[generation] = identity
    return identity


def _spec_of(tenant: TenantSpace) -> EmbeddingSpec | None:
    return topology.spec_from_meta({"embedding": tenant.spec})


def _is_original_family(tenant: TenantSpace, spec: EmbeddingSpec) -> bool:
    """Whether the tenant's space is the one the original family holds.

    An unpinned identity (the seed's) constrains only what it knows, so it matches a family
    whose index recorded a tokenizer hash; a pinned one never matches an index that did not.
    """
    original = original_family_identity()
    if original is None:
        # A family that records no identity is the one the personal seed describes.
        return tenant.organization_id is None or not tenant.explicit
    own = identity_from_meta({"embedding": tenant.spec})
    if own is None:
        return False
    return tenant.space_key == original.space_key() or own.matches(original)


def target_family(organization_id: int | None, space_key: str, spec: dict[str, Any]) -> str | None:
    """The family ``organization_id`` would read after a flip to this space: ``None`` = original.

    A space whose identity is the one the original family holds routes there (``resolve``), so a
    move INTO it must copy into that family, not into a named one that nothing would read. It is
    the same decision :func:`resolve` makes for an explicit row.
    """
    tenant = TenantSpace(
        organization_id=organization_id,
        explicit=True,
        space_id=0,
        space_uuid=uuid.uuid4(),
        space_key=space_key,
        spec=spec,
        pending_space_id=None,
        generation=0,
    )
    parsed = _spec_of(tenant)
    if parsed is not None and _is_original_family(tenant, parsed):
        return None
    return space_key


def _named_provider(spec: EmbeddingSpec) -> tuple[EmbeddingProvider | None, str | None]:
    """The remote provider that embeds in a named space, or ``(None, reason)``."""
    if settings.SEARCH_EMBEDDING_PROVIDER != PROVIDER_REMOTE:
        return None, REASON_NO_PROVIDER
    try:
        return factory.provider_for_spec(replace(spec, provider=PROVIDER_REMOTE)), None
    except (EmbeddingEgressRefusedError, ValueError):
        logger.warning("No embedding provider for space %s", spec.model, exc_info=True)
        return None, REASON_NO_PROVIDER


def _original_handle(
    organization_id: int | None, space_key: str, spec: EmbeddingSpec | None, generation: int
) -> SpaceHandle:
    provider = factory.get_embedding_provider()
    original = original_family_identity()
    health_key = original.space_key() if original is not None else space_key
    return SpaceHandle(
        organization_id=organization_id,
        space_key=space_key,
        family=None,
        read_alias=topology.read_alias(),
        write_alias=topology.write_alias(),
        declared_spec=spec,
        provider=provider,
        generation=generation,
        health_key=health_key,
        mismatch=registry.mismatched_spaces().get(health_key),
    )


def resolve(organization_id: int | None) -> SpaceHandle:
    """The space ``organization_id`` reads and writes (``None`` = the personal scope).

    A deployment whose tenant table has no row (before v476's seed, or one it lost) routes to
    the original family with the active provider: today's behaviour, never a guess at a named
    family.
    """
    tenant = resolve_tenant_space(organization_id)
    if tenant is None:
        return _original_handle(organization_id, DEFAULT_EMBEDDING_SPACE, None, 0)
    spec = _spec_of(tenant)
    if spec is None:
        logger.error("Space %s has no readable spec", tenant.space_key)
        return _unservable(tenant, REASON_NO_SPEC)
    if _is_original_family(tenant, spec):
        return _original_handle(organization_id, tenant.space_key, spec, tenant.generation)
    provider, reason = _named_provider(spec)
    return SpaceHandle(
        organization_id=organization_id,
        space_key=tenant.space_key,
        family=tenant.space_key,
        read_alias=topology.read_alias(tenant.space_key),
        write_alias=topology.write_alias(tenant.space_key),
        declared_spec=spec,
        provider=provider,
        generation=tenant.generation,
        health_key=tenant.space_key,
        mismatch=reason or registry.mismatched_spaces().get(tenant.space_key),
    )


def _unservable(tenant: TenantSpace, reason: str) -> SpaceHandle:
    """A handle for a space whose spec cannot be read: keyword search only, aliases named."""
    placeholder = EmbeddingSpec(
        model="unknown",
        revision=None,
        dimension=0,
        window_tokens=0,
        space_type="cosinesimil",
        provider=PROVIDER_REMOTE,
    )
    return SpaceHandle(
        organization_id=tenant.organization_id,
        space_key=tenant.space_key,
        family=tenant.space_key,
        read_alias=topology.read_alias(tenant.space_key),
        write_alias=topology.write_alias(tenant.space_key),
        declared_spec=placeholder,
        provider=None,
        generation=tenant.generation,
        health_key=tenant.space_key,
        mismatch=reason,
    )


def retried_across_flip[**P, T](fn: Callable[P, T]) -> Callable[P, T]:
    """Run a tenant-scoped chunk read once, and once more if the tenant flipped meanwhile.

    The wrapped function resolves its own handle from its ``organization_id`` argument. A flip
    (``search_tenant_space.generation`` moved) between the start and the end of the call means
    the answer was embedded in one space and sent to the other, so it is computed again, now
    entirely in the new one. One retry only: flips are minutes apart at the very least.
    """
    signature = inspect.signature(fn)

    @functools.wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
        organization_id = signature.bind(*args, **kwargs).arguments.get("organization_id")
        before = resolve_tenant_space(organization_id)
        result = fn(*args, **kwargs)
        after = resolve_tenant_space(organization_id)
        if before is not None and after is not None and before.generation != after.generation:
            logger.info("A chunk read straddled a tenant space flip; retrying once")
            return fn(*args, **kwargs)
        return result

    return wrapper
