"""``tenant_space(org)`` cached per process, invalidated by a per-tenant Redis counter (#978).

Plan section 10.4: a space is resolved on every search, so it is read from Postgres once per
GENERATION, not once per request.

Cache contract (``app/core/CLAUDE.md``, caching rule):

1. Invalidation signal: the Redis counter ``tenant_space_generation:{org_id|personal}``. A cached
   entry is only returned while the counter still equals the one it was loaded under.
2. Complete: :func:`bump_generation` is the only writer, and every change to a tenant's space
   (a flip, a pending assignment, a new organization row) must call it after its commit.
3. Emitted at the end of the write that changed the row, after the commit: a reader that sees
   the new counter then reloads the committed row.

A Redis outage reads as "unknown generation": nothing is cached and every call reads Postgres,
which is slower but never stale.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from redis.exceptions import RedisError

from app.services.search import space_queries
from app.services.search.space_queries import TenantSpace

logger = logging.getLogger(__name__)

_KEY = "tenant_space_generation:{tenant}"

_lock = threading.Lock()
_cache: dict[str, tuple[int, TenantSpace | None]] = {}


def _tenant_label(organization_id: int | None) -> str:
    return "personal" if organization_id is None else str(organization_id)


def current_generation(organization_id: int | None) -> int | None:
    """The tenant's counter, or ``None`` when Redis cannot answer."""
    from app.core.redis import get_request_redis

    try:
        raw = get_request_redis().get(_KEY.format(tenant=_tenant_label(organization_id)))
    except RedisError as exc:
        logger.warning("Could not read the tenant space generation: %s", exc)
        return None
    return int(raw or 0)


def bump_generation(organization_id: int | None) -> int:
    """Advance the tenant's counter after its row changed and committed."""
    from app.core.redis import get_request_redis

    label = _tenant_label(organization_id)
    value = int(get_request_redis().incr(_KEY.format(tenant=label)))
    with _lock:
        _cache.pop(label, None)
    return value


def _load_from_database(organization_id: int | None) -> TenantSpace | None:
    from app.db.session_utils import session_scope

    with session_scope() as db:
        return space_queries.tenant_space(db, organization_id)


def resolve_tenant_space(
    organization_id: int | None,
    *,
    loader: Callable[[int | None], TenantSpace | None] = _load_from_database,
) -> TenantSpace | None:
    """The tenant's space, from the cache while the generation has not moved."""
    label = _tenant_label(organization_id)
    generation = current_generation(organization_id)
    if generation is not None:
        with _lock:
            cached = _cache.get(label)
        if cached is not None and cached[0] == generation:
            return cached[1]
    space = loader(organization_id)
    if generation is not None:
        with _lock:
            _cache[label] = (generation, space)
    return space


def reset_cache() -> None:
    """Forget every cached tenant (tests)."""
    with _lock:
        _cache.clear()
