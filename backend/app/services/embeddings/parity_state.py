"""Where the startup parity verdict lives, so every process honours it (#1232).

The check runs once per boot in the API and on the bootstrap beat tick, but the indexing
workers and every API replica must obey its answer, so the verdict is a Redis key per
(provider, model, revision). Readers cache it in-process for :data:`_CACHE_TTL_S`.

Cache contract (``app/core/CLAUDE.md``, caching rule): (1) invalidation signal: a new verdict
written by :func:`record`, or :func:`reset_cache` on a model switch; (2) complete because
:func:`record` is the only writer; (3) emitted at the end of ``parity.run_startup_check``,
after the comparison it describes. A Redis outage keeps the last value this process read and
fails closed (not accepted) when it never read one.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import asdict
from dataclasses import dataclass

from redis.exceptions import RedisError

from .types import EmbeddingSpec

logger = logging.getLogger(__name__)

_KEY = "search:embedding_parity:{provider}:{model}:{revision}"
_CACHE_TTL_S = 30.0

PARITY_OK = "ok"
PARITY_REFUSED = "refused"
PARITY_NOT_APPLICABLE = "not_applicable"


@dataclass(frozen=True)
class ParityVerdict:
    """Outcome of one parity check. ``ok`` is what gates the provider."""

    state: str
    ok: bool
    min_cosine: float | None
    detail: str


_lock = threading.Lock()
_cache: dict[str, tuple[float, bool]] = {}


def _key(spec: EmbeddingSpec) -> str:
    return _KEY.format(provider=spec.provider, model=spec.model, revision=spec.revision or "-")


def record(spec: EmbeddingSpec, verdict: ParityVerdict) -> None:
    """Persist a verdict for every process (best effort: logged, never raised)."""
    from app.core.redis import get_request_redis

    key = _key(spec)
    try:
        get_request_redis().set(key, json.dumps({**asdict(verdict), "at": time.time()}))
    except RedisError:
        logger.exception("Could not record the embedding parity verdict")
    with _lock:
        _cache[key] = (time.monotonic(), verdict.ok)


def accepted(spec: EmbeddingSpec) -> bool:
    """Whether the last recorded verdict for ``spec`` allows it to embed."""
    key = _key(spec)
    now = time.monotonic()
    with _lock:
        cached = _cache.get(key)
    if cached is not None and now - cached[0] < _CACHE_TTL_S:
        return cached[1]
    from app.core.redis import get_request_redis

    try:
        raw = get_request_redis().get(key)
    except RedisError:
        logger.warning("Embedding parity verdict unreadable; keeping last known", exc_info=True)
        return cached[1] if cached is not None else False
    ok = False
    if raw:
        try:
            ok = bool(json.loads(raw).get("ok"))
        except (ValueError, AttributeError):
            ok = False
    with _lock:
        _cache[key] = (now, ok)
    return ok


def reset_cache() -> None:
    """Forget cached verdicts in this process."""
    with _lock:
        _cache.clear()
