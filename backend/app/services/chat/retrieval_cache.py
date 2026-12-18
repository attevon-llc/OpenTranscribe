"""Retrieval caching for chat.

Retrieval is the slowest non-LLM stage (OpenSearch round trip + optional
cross-encoder scoring). Repeat questions are common in practice — a user
rephrasing, regenerating an answer, or several people asking the same thing about
a shared meeting — so a short-lived cache removes a visible chunk of latency.

Keys bind everything that changes the result: user, tenant, normalized query,
resolved scope and the admin settings revision. A retune or a scope change
therefore misses rather than serving stale shape. Cached entries are
**post-retrieval, pre-masking**: masking is per-user policy applied downstream,
so a cache hit never bypasses redaction.

⚠️ **The key is deliberately ACL-blind — it does NOT bind who currently has
access to the cached file(s).** A share revocation is invisible to the key
itself; it only invalidates via ``bump_corpus_version()``, which
``update_file_access_index`` (the one place that rewrites
``accessible_user_ids``) now calls unconditionally after its
``update_by_query`` loop completes. Widening the key to include ACL state was
rejected: ACL membership is per-caller and per-file, so it would fragment the
cache into one entry per accessible-set rather than one per query/scope, for a
property that already has a working invalidation path.

Every failure degrades to a miss — the cache can never be the reason a chat fails.
"""

from __future__ import annotations

import hashlib
import json
import logging

from opensearchpy.exceptions import OpenSearchException
from redis.exceptions import RedisError

from app.services.search.chunk_retrieval import ChunkHit
from app.services.search.space_routing import SpaceHandle

logger = logging.getLogger(__name__)

_KEY = "chat:retr:{user_id}:{org}:{digest}"
_CORPUS_VERSION_KEY = "chat:corpus:version"


def _normalize(query: str) -> str:
    return " ".join((query or "").lower().split())


def corpus_version() -> str:
    """Monotonic marker for "the searchable corpus as it is right now".

    Mixed into every cache key so that any change to indexed transcript content
    makes previously cached results **unreachable** rather than merely stale.
    That matters more than hit rate: without it, for up to the cache TTL an
    answer could quote a recording that has since been deleted or quarantined,
    and cite a link that now 404s.

    Deliberately GLOBAL rather than per-user. Deletion doesn't know the owner,
    and chat retrieves shared recordings — so the person who edits a transcript
    is frequently not the person whose cache must be invalidated. A global
    counter is the only granularity that is actually correct here; the cost is
    that any indexing write cools every chat cache, which is acceptable for a
    pure latency optimization with a 5-minute lifetime.

    Returns:
        The current version as a string ("0" when Redis is unreachable, which
        degrades to the previous always-same-key behaviour).
    """
    try:
        from app.core.redis import get_request_redis

        raw = get_request_redis().get(_CORPUS_VERSION_KEY)
        return raw.decode() if isinstance(raw, bytes) else str(raw or "0")
    except RedisError:
        logger.warning("Chat corpus version read failed; using the default version", exc_info=True)
        return "0"


def bump_corpus_version() -> None:
    """Invalidate every cached retrieval, because indexed content changed.

    Called from the chunk indexing and deletion paths, and from
    ``tasks.search_file_field_tasks.update_file_access_index`` — the ACL rewrite a
    collection share grant/revocation or group-membership change triggers —
    unconditionally, after its ``update_by_query`` loop completes (including
    when it reports errors: a bump is never incorrect, only occasionally
    unnecessary, and the case that matters most is exactly the one where the
    index write may be incomplete). That call site was chosen over bumping
    synchronously from the endpoints that dispatch it: those dispatch
    ``.delay()``, so a bump made there races the in-flight ACL rewrite —
    the next query would miss, run against the still-stale index, get the
    revoked chunks anyway, and re-cache them under the new version for a fresh
    TTL. Bumping only after the write is visible closes that window instead of
    widening it. A Redis failure (``RedisError``) is logged and swallowed:
    indexing must not fail because a chat cache marker could not be written
    (the cost of that failure is a stale cache entry for at most the TTL, not a
    broken pipeline). Anything else is a programming error and propagates.
    """
    try:
        from app.core.redis import get_request_redis

        get_request_redis().incr(_CORPUS_VERSION_KEY)
    except RedisError:
        logger.warning(
            "Chat corpus version bump failed; cached retrievals may be stale for up to the TTL",
            exc_info=True,
        )


def scope_hash(
    file_uuids: list[str] | None,
    speakers: list[str] | None = None,
    exclude_file_uuids: list[str] | None = None,
) -> str:
    """Stable digest of a resolved scope (``None`` files = all accessible).

    Speakers are part of the scope identity: without them, "what did Dana say
    about pricing" and "what did Ravi say about pricing" would share a cache
    entry and one would be answered with the other's passages. So are the files
    left out of the query (the caller's hidden files): hiding one must not be
    answered from a pool that still holds it. With nothing excluded the digest is
    the one it always was.
    """
    files_part = "all" if file_uuids is None else ",".join(sorted(file_uuids))
    speakers_part = ",".join(sorted(speakers)) if speakers else ""
    material = f"{files_part}|{speakers_part}"
    if exclude_file_uuids:
        material += f"|x{','.join(sorted(exclude_file_uuids))}"
    return hashlib.sha256(material.encode()).hexdigest()[:16]


def space_token(space: SpaceHandle) -> str:
    """Names the vector space AND the tenant's flip generation a retrieval was made in.

    A cached result and a cached query vector are only valid in the space that produced them:
    after a tenant move the same text retrieves other chunks, and its vector means nothing
    next to the old model's.
    """
    return f"{space.space_key}.g{space.generation}"


def cache_key(
    *,
    user_id: int,
    organization_id: int | None,
    query: str,
    scope_digest: str,
    settings_rev: str,
    search_mode: str,
    space: SpaceHandle,
    corpus_rev: str | None = None,
    text_fields_preset: str = "default",
) -> str:
    """Build the cache key for one retrieval.

    The key binds everything that can change the answer: who is asking, in which
    tenant, the normalized question, the resolved file scope, the admin settings
    revision, the retrieval mode, the corpus version and the tenant's vector space and its
    generation (:func:`space_token`). Miss on any of them.

    Args:
        text_fields_preset: The #506 BM25 field preset (see
            ``chunk_retrieval.resolve_text_field_preset``) the retrieval was — or
            will be — run under. ⚠️ **Load-bearing, not decoration.** This cache
            sits directly in front of ``retrieve_chunks``/``retrieve_digests``,
            both of which now accept a ``text_fields`` override; without this
            parameter in the key, an arm run under one preset would serve its
            cached hits to a request asking for a different preset for up to
            the cache TTL, silently voiding the comparison. Defaults to
            ``"default"`` so every caller that has not been taught about
            presets yet keeps hitting the same bucket it always has.
        corpus_rev: Corpus version; None reads the current one.
        organization_id: Active tenant scope, or None for personal scope.
        query: The normalized question.
        scope_digest: Digest of the resolved file scope.
        search_mode: ``hybrid`` | ``semantic`` | ``keyword``.
        settings_rev: Revision of the admin settings.
        space: The tenant's vector space.
        user_id: The requesting user's id.
    """
    corpus = corpus_rev if corpus_rev is not None else corpus_version()
    material = (
        f"{_normalize(query)}|{scope_digest}|{settings_rev}|{search_mode}|c{corpus}"
        f"|tf{text_fields_preset}|s{space_token(space)}"
    )
    digest = hashlib.sha256(material.encode()).hexdigest()[:32]
    return _KEY.format(user_id=user_id, org=organization_id or 0, digest=digest)


def get_cached(key: str) -> list[ChunkHit] | None:
    """Return cached hits for ``key``, or None on miss/error."""
    try:
        from app.core.redis import get_request_redis

        raw = get_request_redis().get(key)
    except RedisError:
        logger.debug("Chat retrieval cache read failed", exc_info=True)
        return None

    if not raw:
        return None
    try:
        payload = json.loads(raw)
        return [ChunkHit.from_cache_dict(item) for item in payload]
    except (ValueError, KeyError, TypeError):  # a corrupt entry is just a miss
        logger.debug("Discarding unreadable chat retrieval cache entry", exc_info=True)
        return None


def set_cached(key: str, hits: list[ChunkHit], ttl_seconds: int) -> None:
    """Store hits under ``key``. No-op when caching is disabled (ttl <= 0)."""
    if ttl_seconds <= 0 or not hits:
        return
    try:
        from app.core.redis import get_request_redis

        payload = json.dumps([hit.to_cache_dict() for hit in hits])
        get_request_redis().setex(key, ttl_seconds, payload)
    except (RedisError, TypeError, ValueError):
        logger.debug("Chat retrieval cache write failed", exc_info=True)


# ---------------------------------------------------------------------------
# Tier 2: semantic cache (opt-in)
#
# The exact cache above only helps when someone asks a byte-identical question.
# In practice people rephrase — "what did we decide about pricing" vs "what was
# the pricing decision" — which is a miss for tier 1 but the same retrieval.
# Tier 2 embeds the question and reuses a recent result whose embedding is
# near-identical.
#
# It is OFF by default because reuse is a judgement call: at a high enough
# threshold it is safe, but a threshold set too low would serve the wrong
# passages, and the failure is invisible (a plausible answer about the wrong
# thing). The cosine floor is admin-tunable and defaults to 0.97.
# ---------------------------------------------------------------------------

#: ``leg_kind`` (#403) is a cache-namespace DISCRIMINATOR, not decoration.
#: Without it a sub-question leg's query is often near-paraphrastic to its
#: PARENT question — "what did the team decide about pricing" vs "pricing
#: decision" — which at the default 0.97 threshold resolves to the parent's
#: OWN cached hits. The fan-out would then return nothing the parent leg had
#: not already found while reporting success, which is worse than the
#: semantic cache being off: the feature looks like it worked and did
#: nothing. Every leg kind gets its OWN namespace (a distinct Redis key), so
#: a sub-question can only ever match a previous sub-question's result, never
#: its parent's. Default ``"main"`` for every pre-existing caller, so the
#: single-leg pipeline (no fan-out involved) is byte-identical to before this
#: parameter existed.
_SEMANTIC_KEY = "chat:semantic:{user_id}:{org}:{leg_kind}"
_SEMANTIC_HISTORY = 50
DEFAULT_LEG_KIND = "main"


def _embed_query(text: str, space: SpaceHandle) -> list[float] | None:
    """Embed a question with the tenant space's provider (None on any failure).

    The provider is the one search uses for that space (``services/embeddings``, #1232): ML
    Commons ``_predict`` by default, or the app-side model, so the cache compares vectors from
    the same space the retrieval queried. A space with no usable provider yields None.
    """
    from app.services.embeddings import EmbeddingProviderError

    if not space.semantic_available or space.provider is None:
        return None
    try:
        return space.provider.embed_query(text)
    except (EmbeddingProviderError, OpenSearchException):  # an enhancement, never a dependency
        logger.debug("Chat semantic cache embedding failed", exc_info=True)
    return None


def _cosine(a: list[float], b: list[float]) -> float:
    """Cosine similarity between two equal-length vectors (0.0 when degenerate)."""
    if len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = sum(x * x for x in a) ** 0.5
    norm_b = sum(y * y for y in b) ** 0.5
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return float(dot / (norm_a * norm_b))


def find_semantic_match(
    *,
    user_id: int,
    organization_id: int | None,
    query: str,
    scope_digest: str,
    settings_rev: str,
    threshold: float,
    space: SpaceHandle,
    leg_kind: str = DEFAULT_LEG_KIND,
) -> tuple[list[ChunkHit], list[float]] | None:
    """Find a recent near-identical question's cached retrieval.

    Entries are scoped by user, tenant, resolved scope AND settings revision, so
    a hit can only ever reuse results the same person would have got for the same
    files under the same configuration.

    Returns:
        ``(hits, embedding)`` on a hit; ``(_, embedding)`` is also returned on a
        miss via :func:`remember_semantic` so the caller need not re-embed —
        here, ``None`` means no usable match (or embedding was unavailable).
    """
    embedding = _embed_query(query, space)
    if embedding is None:
        return None

    # A reworded question must not reuse passages from a corpus that has
    # since changed, exactly like the exact-match tier.
    corpus = corpus_version()

    try:
        from app.core.redis import get_request_redis

        redis_key = _SEMANTIC_KEY.format(
            user_id=user_id, org=organization_id or 0, leg_kind=leg_kind
        )
        raw = get_request_redis().get(redis_key)
        entries = json.loads(raw) if raw else []
    except (RedisError, ValueError):
        logger.debug("Chat semantic cache read failed", exc_info=True)
        return None

    best_key: str | None = None
    best_score = 0.0
    for entry in entries:
        if (
            entry.get("scope") != scope_digest
            or entry.get("rev") != settings_rev
            or entry.get("corpus") != corpus
            or entry.get("space") != space_token(space)
        ):
            continue
        score = _cosine(embedding, entry.get("vector") or [])
        if score > best_score:
            best_score = score
            best_key = entry.get("key")

    if best_key is None or best_score < threshold:
        return None

    hits = get_cached(best_key)
    if hits is None:
        return None  # the tier-1 entry expired under us

    logger.info("Chat semantic cache hit (cosine %.4f >= %.2f)", best_score, threshold)
    return hits, embedding


#: Atomic read-append-trim-write. `remember_semantic` used to do this as a
#: plain GET followed by a later SETEX, which races under a parallel fan-out
#: (#403): two legs finishing within the same window both read the same
#: starting list, each append their own entry, and whichever SETEX lands
#: second silently discards the other leg's write. A Lua script runs the
#: whole read-modify-write as one atomic step on the Redis server, so two
#: concurrent legs' entries always both survive. `cjson` is a Redis-bundled
#: library, not a Python dependency.
_REMEMBER_SCRIPT = """
local raw = redis.call('GET', KEYS[1])
local entries
if raw then
  entries = cjson.decode(raw)
else
  entries = {}
end
table.insert(entries, cjson.decode(ARGV[2]))
local n = #entries
local max_history = tonumber(ARGV[3])
if n > max_history then
  local trimmed = {}
  for i = n - max_history + 1, n do
    table.insert(trimmed, entries[i])
  end
  entries = trimmed
end
redis.call('SETEX', KEYS[1], ARGV[1], cjson.encode(entries))
return 1
"""


def remember_semantic(
    *,
    user_id: int,
    organization_id: int | None,
    query: str,
    cache_key_value: str,
    scope_digest: str,
    settings_rev: str,
    ttl_seconds: int,
    space: SpaceHandle,
    embedding: list[float] | None = None,
    leg_kind: str = DEFAULT_LEG_KIND,
) -> None:
    """Record this question's embedding so a later rephrasing can reuse it.

    Args:
        leg_kind: The cache-namespace discriminator — see the module-level
            note on :data:`_SEMANTIC_KEY`. Must match whatever
            :func:`find_semantic_match` for this leg is called with, or the
            two operate on different keys and nothing is ever found.
        cache_key_value: The tier-1 cache key of this retrieval.
        embedding: The question embedding.
        organization_id: Active tenant scope, or None for personal scope.
        query: The normalized question.
        scope_digest: Digest of the resolved file scope.
        settings_rev: Revision of the admin settings.
        space: The tenant's vector space.
        ttl_seconds: How long the entry lives.
        user_id: The requesting user's id.
    """
    if ttl_seconds <= 0:
        return
    vector = embedding if embedding is not None else _embed_query(query, space)
    if vector is None:
        return

    redis_key = _SEMANTIC_KEY.format(user_id=user_id, org=organization_id or 0, leg_kind=leg_kind)
    entry = json.dumps(
        {
            "key": cache_key_value,
            "vector": vector,
            "scope": scope_digest,
            "rev": settings_rev,
            "corpus": corpus_version(),
            "space": space_token(space),
        }
    )
    try:
        from app.core.redis import get_request_redis

        get_request_redis().eval(
            _REMEMBER_SCRIPT, 1, redis_key, ttl_seconds, entry, _SEMANTIC_HISTORY
        )
    except RedisError:
        logger.debug("Chat semantic cache write failed", exc_info=True)
