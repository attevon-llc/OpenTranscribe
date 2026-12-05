"""Where the transcript-chunk plane lives: versioned indices behind a read and a write alias.

``docs/design/v080_search_embeddings_plan.md`` section 3.1 (#1232 Lane A, #978's migration rule):

| Name | Kind | Points at |
|---|---|---|
| ``transcript_chunks_v6_0001`` … | concrete index | storage; ``_meta.embedding`` = its ``EmbeddingSpec`` |
| ``transcript_search`` (:func:`read_alias`) | alias | the LIVE index only — every read |
| ``transcript_chunks`` (:func:`write_alias`) | alias | live (``is_write_index``) plus any building or retained index |

Reads never span two indices (duplicates; a kNN query across two dimensions fails). Rewrites
and deletes (``update_by_query``, ``delete_by_query``) go through the write alias so they reach
a building or retained index too: otherwise an ACL revoke or an erasure that runs mid-build is
lost in the new index. A bulk ``index`` action through the write alias lands only in the write
index (https://docs.opensearch.org/latest/im-plugin/index-alias/), so a rebuild names its
building index concretely, and a by-id read (``mget``) names :func:`write_index` concretely.

Several vector spaces (#978 phase 2, plan section 10.1 option S1) are one index family each:
``transcript_chunks__<space>_0001`` behind ``transcript_search__<space>`` (read) and
``transcript_chunks__<space>`` (write). Every function below that names an alias or an index
takes ``space_key=None`` for the original family (the names in the table above, unchanged for
every install that never adds a space). Every concrete index of every family is also a member of
:func:`all_alias`, the global REWRITE alias with no write index: an ACL change, an availability
stamp or an erasure that must reach every copy of a file goes through it, and a bulk ``index``
action to it fails loudly by design.

Before the one-time migration the write alias name is still a concrete index (``legacy``);
every helper here answers for that state too, so callers never branch on it.

The alias moves themselves are built here as pure action lists and sent through the shared
``opensearch_service/alias_swap.py`` (one atomic ``_aliases`` call each).
"""

from __future__ import annotations

import dataclasses
import functools
import logging
import re
import threading
from collections.abc import Callable
from collections.abc import Iterable
from dataclasses import asdict
from dataclasses import dataclass
from typing import Any

from opensearchpy.exceptions import NotFoundError
from opensearchpy.exceptions import OpenSearchException
from redis.exceptions import RedisError

from app.core.config import settings
from app.services.embeddings.types import EmbeddingSpec
from app.services.opensearch_service import client as _client
from app.services.opensearch_service.alias_swap import AliasAction

from .index_schema import _INDEX_VERSION
from .index_schema import CHUNKS_ALIAS_NAME

logger = logging.getLogger(__name__)


#: Redis counter bumped on every swap or rollback. Query-side caches of "which spec and which
#: model embed queries" key on it, so every process notices a swap made by another one.
GENERATION_KEY = "chunks_index_generation"

_SEQUENCE_DIGITS = 4


def read_alias(space_key: str | None = None) -> str:
    """The alias every search, count, aggregation and kNN read uses (per space)."""
    return CHUNKS_ALIAS_NAME if space_key is None else f"{CHUNKS_ALIAS_NAME}__{space_key}"


def write_alias(space_key: str | None = None) -> str:
    """The alias bulk writes, rewrites and deletes use (the historical concrete name)."""
    base = settings.OPENSEARCH_CHUNKS_INDEX
    return base if space_key is None else f"{base}__{space_key}"


def all_alias() -> str:
    """``transcript_chunks_all``: every concrete index of every space, rewrites only."""
    return f"{write_alias()}_all"


def versioned_index_name(
    sequence: int, version: int = _INDEX_VERSION, space_key: str | None = None
) -> str:
    """``transcript_chunks_v6_0001`` for ``sequence`` 1 at schema ``version`` 6.

    A named space has no schema version in its name: ``transcript_chunks__<space>_0001``.
    """
    digits = f"{sequence:0{_SEQUENCE_DIGITS}d}"
    if space_key is not None:
        return f"{write_alias(space_key)}_{digits}"
    return f"{write_alias()}_v{version}_{digits}"


def versioned_pattern(space_key: str | None = None) -> str:
    """Wildcard matching every versioned chunk index of one family (snapshots, listing)."""
    return f"{write_alias(space_key)}_v*" if space_key is None else f"{write_alias(space_key)}_*"


def _name_re(space_key: str | None = None) -> re.Pattern[str]:
    digits = rf"(?P<seq>\d{{{_SEQUENCE_DIGITS},}})"
    if space_key is not None:
        return re.compile(rf"^{re.escape(write_alias(space_key))}_{digits}$")
    return re.compile(rf"^{re.escape(write_alias())}_v\d+_{digits}$")


def space_key_of_index(index: str) -> str | None:
    """The space key a named family's concrete index name carries, else ``None``.

    ``transcript_chunks__<space>_0001`` -> ``<space>``; the original family's names (and any
    other string) give ``None``.
    """
    prefix = f"{write_alias()}__"
    if not index.startswith(prefix):
        return None
    match = re.match(rf"^(?P<space>.+)_\d{{{_SEQUENCE_DIGITS},}}$", index[len(prefix) :])
    return match.group("space") if match else None


def parse_sequence(index: str, space_key: str | None = None) -> int | None:
    """The sequence number of a versioned index name, or ``None`` for any other name."""
    match = _name_re(space_key).match(index)
    return int(match.group("seq")) if match else None


def next_index_name(
    existing: list[str], version: int = _INDEX_VERSION, space_key: str | None = None
) -> str:
    """The next versioned name: one past the highest sequence of ANY schema version.

    Sequences never repeat across versions, so a name is never reused after a deletion.
    """
    sequences = [s for s in (parse_sequence(n, space_key) for n in existing) if s is not None]
    return versioned_index_name(max(sequences, default=0) + 1, version, space_key)


# --------------------------------------------------------------------------------------
# Alias moves (pure). Each list is sent as ONE atomic _aliases request.
# --------------------------------------------------------------------------------------


def create_actions(index: str, space_key: str | None = None) -> list[AliasAction]:
    """A fresh install (or a new space): the first index behind both aliases and the all alias."""
    return [
        AliasAction.add(index, write_alias(space_key), is_write_index=True),
        AliasAction.add(index, read_alias(space_key)),
        AliasAction.add(index, all_alias()),
    ]


def all_alias_actions(indices: Iterable[str]) -> list[AliasAction]:
    """Add existing indices to :func:`all_alias` (idempotent; backfills pre-#978 planes)."""
    return [AliasAction.add(index, all_alias()) for index in indices]


def migration_actions(legacy: str, index: str) -> list[AliasAction]:
    """Replace the legacy concrete index with ``index`` behind both aliases.

    ``remove_index`` and the adds must be one call: between a separate delete and a separate
    alias create, a writer would auto-create a concrete ``transcript_chunks`` with a dynamic
    mapping. ``remove_index`` runs before the other actions.
    """
    return [AliasAction.remove_index(legacy), *create_actions(index)]


def attach_building_actions(
    live: str, building: str, space_key: str | None = None
) -> list[AliasAction]:
    """Put ``building`` into the write alias for rewrites, without the write flag.

    The live index's flag is restated: with two members and no explicit write index the alias
    would reject every bulk write. ``building`` joins :func:`all_alias` too.
    """
    return [
        AliasAction.add(live, write_alias(space_key), is_write_index=True),
        AliasAction.add(building, write_alias(space_key), is_write_index=False),
        AliasAction.add(building, all_alias()),
    ]


def swap_actions(old: str, new: str, space_key: str | None = None) -> list[AliasAction]:
    """Move reads and the write flag to ``new``; keep ``old`` reachable for rewrites only."""
    return [
        AliasAction.add(new, write_alias(space_key), is_write_index=True),
        AliasAction.add(old, write_alias(space_key), is_write_index=False),
        AliasAction.remove(old, read_alias(space_key)),
        AliasAction.add(new, read_alias(space_key)),
    ]


def retire_actions(index: str) -> list[AliasAction]:
    """Delete a retained or abandoned index; its alias memberships go with it."""
    return [AliasAction.remove_index(index)]


# --------------------------------------------------------------------------------------
# Reading the live topology
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ChunkTopology:
    """The chunk plane as the cluster reports it.

    Attributes:
        legacy: The write alias name is still a concrete index (not yet migrated).
        read_indices: Concrete indices behind the read alias (exactly one when healthy).
        write_index: The write alias's write index (the legacy name when ``legacy``).
        rewrite_indices: Every concrete index a rewrite through the write alias reaches.
    """

    legacy: bool
    read_indices: tuple[str, ...]
    write_index: str | None
    rewrite_indices: tuple[str, ...]

    @property
    def exists(self) -> bool:
        """Whether there is any chunk index at all."""
        return self.legacy or bool(self.rewrite_indices)

    @property
    def live_index(self) -> str | None:
        """The one concrete index reads hit, or ``None`` when there is not exactly one."""
        if len(self.read_indices) == 1:
            return self.read_indices[0]
        if self.legacy and not self.read_indices:
            return write_alias()
        return None

    @property
    def retained_indices(self) -> tuple[str, ...]:
        """Members of the write alias that are neither live nor the write index."""
        live = set(self.read_indices) | {self.write_index}
        return tuple(i for i in self.rewrite_indices if i not in live)


def topology_from_aliases(
    response: dict[str, Any], *, legacy: bool, space_key: str | None = None
) -> ChunkTopology:
    """Build a :class:`ChunkTopology` from a ``GET /_alias/<read>,<write>`` response (pure)."""
    reads: list[str] = []
    rewrites: list[str] = []
    writer: str | None = None
    read, write = read_alias(space_key), write_alias(space_key)
    for index, entry in sorted(response.items()):
        aliases = (entry or {}).get("aliases") or {}
        if read in aliases:
            reads.append(index)
        if write in aliases:
            rewrites.append(index)
            if (aliases[write] or {}).get("is_write_index"):
                writer = index
    if writer is None and len(rewrites) == 1:
        writer = rewrites[0]  # a single-member alias is implicitly its write index
    if legacy:
        writer = write
        rewrites = [write]
    return ChunkTopology(legacy, tuple(reads), writer, tuple(rewrites))


def describe(client: Any | None = None, space_key: str | None = None) -> ChunkTopology:
    """Ask the cluster for the current topology of one space's family (default: the original).

    Raises:
        OpenSearchException: the cluster could not answer. A topology is never guessed.
    """
    client = client or _client.opensearch_client
    if client is None:
        return ChunkTopology(False, (), None, ())
    write = write_alias(space_key)
    # Only the original family can still be a concrete index (the pre-#1232 layout).
    legacy = (
        space_key is None
        and bool(client.indices.exists(index=write))
        and not bool(client.indices.exists_alias(name=write))
    )
    try:
        response = client.indices.get_alias(name=f"{read_alias(space_key)},{write}")
    except NotFoundError:
        response = {}
    return topology_from_aliases(response or {}, legacy=legacy, space_key=space_key)


def live_indices(client: Any | None = None) -> tuple[str, ...]:
    """The live concrete index of EVERY family: the original one and each named space's.

    For an index-level operation that must reach every vector space (an analyzer reload).
    Empty when no family has a live index.

    Raises:
        OpenSearchException: the cluster could not answer.
    """
    client = client or _client.opensearch_client
    if client is None:
        return ()
    found: set[str] = set()
    original = describe(client).live_index
    if original is not None:
        found.add(original)
    try:
        # Each named family's read alias points at exactly its live index.
        response = client.indices.get_alias(name=f"{read_alias()}__*")
    except NotFoundError:
        response = {}
    found.update(response or {})
    return tuple(sorted(found))


def list_versioned_indices(client: Any | None = None, space_key: str | None = None) -> list[str]:
    """Every concrete versioned chunk index of one family, in or out of an alias."""
    client = client or _client.opensearch_client
    if client is None:
        return []
    try:
        response = client.indices.get_alias(
            index=versioned_pattern(space_key), params={"allow_no_indices": "true"}
        )
    except NotFoundError:
        return []
    return sorted(name for name in (response or {}) if parse_sequence(name, space_key) is not None)


@dataclass(frozen=True)
class ChunkIndexTarget:
    """A concrete index a rebuild writes into, with the vector space it must be written in.

    Attributes:
        index: The concrete (building, or retained for a rollback) index.
        spec: The ``EmbeddingSpec`` its vectors are made with.
        ingest_pipeline: The pipeline a bulk action names under the ``opensearch`` provider.
        provenance: The ``embedding_model`` label stamped on its documents (#437).
        space_stamp: The ``embedding_space`` value its documents carry (``default`` in the
            original family, the space key in a named one).
    """

    index: str
    spec: EmbeddingSpec
    ingest_pipeline: str | None
    provenance: str
    space_stamp: str = "default"


def live_index(client: Any | None = None, space_key: str | None = None) -> str | None:
    """The concrete index reads hit (the legacy name before the migration)."""
    return describe(client, space_key).live_index


def write_index(client: Any | None = None, space_key: str | None = None) -> str | None:
    """The concrete index bulk writes land in, for by-id reads (``mget``) that need one."""
    return describe(client, space_key).write_index


# --------------------------------------------------------------------------------------
# The vector space each index carries, and the generation counter
# --------------------------------------------------------------------------------------


def spec_to_meta(spec: EmbeddingSpec) -> dict[str, Any]:
    """The ``_meta.embedding`` block for ``spec``."""
    return asdict(spec)


def spec_from_meta(meta: dict[str, Any] | None) -> EmbeddingSpec | None:
    """Read ``_meta.embedding`` back; ``None`` for an index created before it existed."""
    block = (meta or {}).get("embedding")
    if not isinstance(block, dict):
        return None
    # The block also carries the SM-A identity keys (space_key, fingerprint, ...).
    fields = {f.name for f in dataclasses.fields(EmbeddingSpec)}
    try:
        return EmbeddingSpec(**{k: v for k, v in block.items() if k in fields})
    except TypeError:
        logger.warning("Unreadable _meta.embedding block: %r", block)
        return None


def index_meta(index: str, client: Any | None = None) -> dict[str, Any]:
    """``mappings._meta`` of one CONCRETE index (``{}`` when it has none)."""
    client = client or _client.opensearch_client
    if client is None:
        return {}
    mapping = client.indices.get_mapping(index=index)
    # Keyed by the concrete name even when asked through an alias; take the only entry.
    entry: dict[str, Any] = mapping.get(index) or next(iter(mapping.values()), {})
    return dict((entry.get("mappings") or {}).get("_meta") or {})


def current_generation() -> int | None:
    """The swap counter, or ``None`` when Redis cannot answer (then nothing may be cached)."""
    from app.core.redis import get_request_redis

    try:
        raw = get_request_redis().get(GENERATION_KEY)
    except RedisError as exc:
        logger.warning("Could not read %s: %s", GENERATION_KEY, exc)
        return None
    return int(raw or 0)


def bump_generation() -> int:
    """Advance the counter after a swap or rollback; every process re-reads its spec."""
    from app.core.redis import get_request_redis

    value = int(get_request_redis().incr(GENERATION_KEY))
    reset_live_spec_cache()
    return value


_spec_lock = threading.Lock()
_spec_cache: dict[int, EmbeddingSpec | None] = {}
_write_index_cache: dict[tuple[int, str], str] = {}


def cached_write_index(space_key: str | None = None) -> str:
    """The concrete write index of one family, cached per generation (a swap or migration bumps it).

    Used on the per-file hot path (the orphan probe's ``mget``), where a topology read per
    file would double its round trips. Falls back to the write alias name when the topology
    cannot be read, which is exactly the pre-migration behaviour.

    Keyed on the family's write alias NAME, not on ``space_key``: the alias is what was
    resolved, and it is derived from ``settings.OPENSEARCH_CHUNKS_INDEX``. Keyed on the space
    alone, a process whose chunk plane was repointed without a generation bump (every
    integration test does it) was handed the previous plane's index, and the orphan probe
    then read an index the prune never wrote to: no stale chunk was ever found or deleted.
    """
    generation = current_generation()
    alias = write_alias(space_key)
    key = (generation, alias) if generation is not None else None
    if key is not None:
        with _spec_lock:
            cached = _write_index_cache.get(key)
        if cached is not None:
            return cached
    try:
        index = write_index(space_key=space_key) or alias
    except OpenSearchException as exc:
        logger.warning("Could not resolve the chunk write index: %s", exc)
        return alias
    if key is not None:
        with _spec_lock:
            for stale in [k for k in _write_index_cache if k[0] != generation]:
                del _write_index_cache[stale]
            _write_index_cache[key] = index
    return index


def live_spec() -> EmbeddingSpec | None:
    """The ``EmbeddingSpec`` of the live index, cached per generation.

    ``None`` for a legacy or pre-#1232 index without ``_meta.embedding``, or when the live
    index cannot be resolved.
    """
    generation = current_generation()
    if generation is not None:
        with _spec_lock:
            if generation in _spec_cache:
                return _spec_cache[generation]
    index = live_index()
    spec = spec_from_meta(index_meta(index)) if index else None
    if generation is not None:
        with _spec_lock:
            _spec_cache.clear()
            _spec_cache[generation] = spec
    return spec


def across_swap[T](run: Callable[[], T]) -> T:
    """Run a chunk-plane read once, and once more if an alias swap landed while it ran.

    A query is embedded in the live index's space before it is sent (the ML Commons model id,
    or an app provider's vector), and the swap can move the read alias in between. The query
    then lands on an index of another space: a 400 for a different dimension, which the
    callers degrade to BM25 or an empty result, or silently wrong neighbours for the same
    dimension. The generation counter (:func:`bump_generation`) is read before and after; a
    change means this answer straddled the swap, so it is computed again, now entirely in the
    new space. A failure that coincides with a swap is retried the same way. One retry only:
    swaps are minutes apart at the very least.
    """
    before = current_generation()
    try:
        result = run()
    except Exception:
        if _moved_since(before):
            logger.info("A chunk read failed across an index swap; retrying once")
            return run()
        raise
    if _moved_since(before):
        logger.info("A chunk read straddled an index swap; retrying once")
        return run()
    return result


def retried_across_swap[**P, T](fn: Callable[P, T]) -> Callable[P, T]:
    """Decorator form of :func:`across_swap` for the chunk-plane read entry points."""

    @functools.wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
        return across_swap(lambda: fn(*args, **kwargs))

    return wrapper


def _moved_since(before: int | None) -> bool:
    after = current_generation()
    return before is not None and after is not None and after != before


def reset_live_spec_cache() -> None:
    """Forget the cached live spec and write index (after a swap, and in tests)."""
    with _spec_lock:
        _spec_cache.clear()
        _write_index_cache.clear()
