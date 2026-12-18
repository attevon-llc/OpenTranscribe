"""Raw chunk retrieval for RAG (issue #52).

``HybridSearchService.search()`` is built for the search UI: it collapses hits by
file, extracts snippets, highlights matches and redacts them for display. RAG needs
the opposite — the *full* text of the individual best-matching chunks, ungrouped, so
they can be reranked and packed into a prompt.

This module reuses the search service's filter construction and hybrid (BM25 +
neural, RRF-fused) query body, then returns flat chunk hits. It deliberately does NOT
share the search response cache: that cache is keyed and shaped for the collapsed UI
response, and unifying the two would couple an interactive display concern to prompt
construction.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from opensearchpy.exceptions import OpenSearchException

from app.core.config import settings
from app.services.opensearch_service import get_opensearch_client
from app.services.search.chunk_index_topology import retried_across_swap
from app.services.search.fusion import FusionConfig
from app.services.search.hybrid_search_service import HybridSearchService
from app.services.search.search_infra import ensure_fusion_pipeline
from app.services.search.semantic_clause import semantic_clause
from app.services.search.space_routing import SpaceHandle
from app.services.search.space_routing import resolve
from app.services.search.space_routing import retried_across_flip

logger = logging.getLogger(__name__)

# Bounds for the adaptive RRF window. A window far larger than the result set
# costs latency for no recall; far smaller loses the tail RRF exists to fuse.
_RRF_WINDOW_MIN = 100

#: The BM25 field list ``_build_body`` has always queried when no override is given —
#: pulled out as a name so ``TEXT_FIELD_PRESET_DEFAULT`` and the hard-coded fallback can
#: never drift apart.
_DEFAULT_TEXT_FIELDS = ("content", "content.exact", "title")

#: Named ``text_fields`` presets for :func:`retrieve_chunks`/:func:`retrieve_digests`
#: (issue #506, the no-stemmed-leg arm). ``"default"`` resolves to ``None`` — the field
#: list this module has always queried, so a caller that never asks for a preset gets a
#: byte-identical query body. ``"no-stem"`` drops the STEMMED ``content`` leg entirely by
#: reusing ``HybridSearchService._get_search_fields``'s own boost logic
#: (``use_exact=True``) rather than hand-rolling a second field list that could drift
#: from the search UI's.
TEXT_FIELD_PRESET_DEFAULT = "default"
TEXT_FIELD_PRESET_NO_STEM = "no-stem"
TEXT_FIELD_PRESETS = (TEXT_FIELD_PRESET_DEFAULT, TEXT_FIELD_PRESET_NO_STEM)


def resolve_text_field_preset(preset: str, *, has_speaker_filter: bool = False) -> list[str] | None:
    """Turn a named ``text_fields`` preset into the field list ``_build_body`` should query.

    Args:
        preset: One of :data:`TEXT_FIELD_PRESETS`.
        has_speaker_filter: Forwarded to ``HybridSearchService._get_search_fields`` — a
            speaker-scoped turn already narrows to one person's chunks, so the
            ``"no-stem"`` preset drops the ``speaker`` field the same way the search UI's
            own boosted field list does.

    Returns:
        ``None`` for ``"default"`` — the caller's existing hard-coded field list applies
        unchanged — or the resolved field list for ``"no-stem"``.

    Raises:
        ValueError: ``preset`` is not one of :data:`TEXT_FIELD_PRESETS`.
    """
    if preset == TEXT_FIELD_PRESET_DEFAULT:
        return None
    if preset == TEXT_FIELD_PRESET_NO_STEM:
        return HybridSearchService()._get_search_fields(has_speaker_filter, use_exact=True)
    raise ValueError(f"Unknown text field preset {preset!r}; expected one of {TEXT_FIELD_PRESETS}")


#: Dataclass fields deliberately NOT round-tripped through the retrieval cache.
#: The test: does the default value mean "not yet done on this read" (exclude)
#: or "we do not know" (include)? ``expanded`` is the former — read-time state,
#: see its own comment (#526). ``language`` was wrongly here by omission until
#: #834: it is document data off the OpenSearch ``_source``, and its default ""
#: reads as an UNKNOWN language to the reranker's three-bucket rule, not as a
#: neutral reset. ``is_llm_summary`` (#464) is the second excluded field: only
#: ``scope_digest_hits`` ever sets it, on a map-tier hit read fresh from Postgres,
#: and map-tier hits are never in the ranked legs this cache holds.
CACHE_EXCLUDED_FIELDS = frozenset({"expanded", "is_llm_summary"})


@dataclass
class ChunkHit:
    """One retrieved document, with everything a citation needs.

    Carries hits from **both** planes. ``digest_section`` is the discriminator
    and it is an explicit field rather than a sign test on ``chunk_index``: the
    negative sentinel is an index-sort implementation detail, and code that
    infers "this is a digest" from it breaks silently the day the sentinel
    scheme changes. ``is_digest`` is the only supported check.
    """

    file_uuid: str
    file_id: int
    chunk_index: int
    content: str
    title: str = ""
    speaker: str | None = None
    start_time: float = 0.0
    end_time: float | None = None
    score: float = 0.0
    #: ISO 639-1 code of the recording this chunk came from, straight off the chunk
    #: document's ``language`` keyword. Empty when the file predates detection.
    #: Read by the chat reranker, which must not reorder text it cannot read.
    #: Round-tripped through the retrieval cache since #834: it is document data,
    #: not read-time state, and its default "" is not a neutral reset — it reads
    #: to the reranker's three-bucket rule as an UNKNOWN language, so dropping it
    #: on a cache hit could turn an all-Spanish pool into an "all unknown" pool
    #: and let the English cross-encoder run on text it cannot read.
    language: str = ""
    #: Section number for a digest document; ``None`` for a transcript chunk.
    digest_section: int | None = None
    #: True once ``chat/context_expansion.py`` has widened this chunk's own
    #: ``start_time``/``end_time``/``content`` to its surrounding exchange
    #: (issue #523). Never set at construction time — only
    #: ``context_expansion._widen_from_segments`` ever writes it — and
    #: deliberately excluded from :meth:`to_cache_dict`/:meth:`from_cache_dict`:
    #: expansion is a READ-TIME step that runs strictly after a retrieval
    #: result is fetched (cached or not), never before, so a cached hit always
    #: round-trips as unexpanded and gets the chance to expand fresh on this
    #: read (issue #526). ``citations.build_citation`` surfaces it as
    #: ``expanded`` so a citation naming a widened span can be told apart from
    #: one naming exactly its own indexed chunk.
    expanded: bool = False
    #: True only for a #464 map-tier hit built from a FRESH ``MediaFile.summary_data``
    #: (``mapreduce.file_summaries.scope_digest_hits``'s ``use_summaries`` branch) rather
    #: than an extractive ``FileFacts.digest`` section. Both shapes set ``digest_section``
    #: (so ``is_digest`` is True for either — the sentence-provenance masker
    #: (``redactor.mask_digests``) must treat them identically, falling through to its
    #: inline masking path for both), but they are DIFFERENT TEXT with different
    #: provenance guarantees: a digest section is extractive (TextRank over transcript
    #: sentences someone actually said), a summary is abstractive (an LLM's interpretation
    #: of the recording). ``citations.build_overview_citations`` reads this to choose
    #: ``KIND_SUMMARY`` vs ``KIND_DIGEST`` — rendering an LLM's own prose with the
    #: extractive-digest badge would misattribute interpretation as a derived quote.
    #: Never set at construction by anything except ``scope_digest_hits``'s summary
    #: branch; excluded from ``to_cache_dict``/``from_cache_dict`` like ``expanded``
    #: above, because a map-tier hit is never a candidate for the Redis retrieval cache
    #: (that cache only ever holds ``result.chunks``/``result.digests``, the RANKED
    #: legs — ``scope_digest_hits`` reads Postgres fresh on every turn).
    is_llm_summary: bool = False

    @property
    def is_digest(self) -> bool:
        """True for a digest hit rather than a chunk hit."""
        return self.digest_section is not None

    def to_cache_dict(self) -> dict[str, Any]:
        """Serialize for the Redis retrieval cache."""
        return {
            "file_uuid": self.file_uuid,
            "file_id": self.file_id,
            "chunk_index": self.chunk_index,
            "content": self.content,
            "title": self.title,
            "speaker": self.speaker,
            "start_time": self.start_time,
            "end_time": self.end_time,
            "score": self.score,
            "language": self.language,
            "digest_section": self.digest_section,
        }

    @classmethod
    def from_cache_dict(cls, raw: dict[str, Any]) -> ChunkHit:
        """Rebuild a hit from :meth:`to_cache_dict`'s output."""
        section = raw.get("digest_section")
        return cls(
            file_uuid=str(raw.get("file_uuid", "")),
            file_id=int(raw.get("file_id", 0)),
            chunk_index=int(raw.get("chunk_index", 0)),
            content=str(raw.get("content", "")),
            title=str(raw.get("title", "")),
            speaker=raw.get("speaker"),
            start_time=float(raw.get("start_time", 0.0)),
            end_time=raw.get("end_time"),
            score=float(raw.get("score", 0.0)),
            # `.get` with a default: live Redis holds entries written by the
            # pre-#834 code with no "language" key (5-min TTL; a deploy does not
            # bump corpus_version), and the new reader must tolerate them.
            language=str(raw.get("language", "")),
            digest_section=None if section is None else int(section),
        )


def dynamic_rrf_window(size: int) -> int:
    """Pick an RRF rank window proportional to how much we actually want back.

    The search UI always fuses over ``SEARCH_RRF_WINDOW_SIZE`` (500) because it
    paginates deep. Chat asks for a few dozen chunks, so a full-size window is
    wasted work — scale with the request and clamp to sane bounds.
    """
    return max(_RRF_WINDOW_MIN, min(size * 4, settings.SEARCH_RRF_WINDOW_SIZE))


#: Ceiling for :func:`scope_aware_pool_size`. Matches the admin ``le`` bound already
#: on both ``chat.rag.candidate_pool`` and ``chat.rag.rerank_max_pairs``
#: (``core/chat_flag_registry.py``) — an operator could already reach this value by
#: hand-configuring either knob, so scaling automatically up to the same number
#: introduces no new ceiling that wasn't already reachable.
SCOPE_AWARE_POOL_CEILING = 500


def scope_aware_pool_size(base: int, *, per_file: int, scope_size: int | None) -> int:
    """Widen a chunk-retrieval size toward covering every file in a bounded scope.

    Issue #975: a fixed pool starves ``diversity_sample`` of raw material once a
    scope holds more files than the pool can cover — a 48-candidate pull over a
    41-file scope concentrates on whichever 1-2 files scored highest, and
    ``diversity_sample`` can only reorder the candidates it is handed. It cannot
    backfill a file OpenSearch never returned in the first place. Scaling the pull
    toward ``per_file`` candidates for every file in scope fixes that at the
    source, rather than asking the narrowing stage to recover material that was
    never fetched.

    Args:
        base: The admin-configured floor (``chat.rag.candidate_pool`` or
            ``chat.rag.rerank_max_pairs``) — never returned smaller than this, so
            an operator's explicit minimum still holds at small scope.
        per_file: Candidates wanted per file in scope. Chat calls this with
            ``chat.rag.max_chunks_per_file``, which is what makes the shipped
            default self-consistent: 12 chunks/file x a ~4-file typical scope is
            48 — today's ``candidate_pool`` default — so an unchanged typical
            scope gets a byte-identical pool size out of this function.
        scope_size: Files in the resolved scope, or ``None``/``0`` for the
            unbounded "all accessible" scope. Left UNSCALED there on purpose: the
            file count is not known without an extra Postgres query on every
            turn, and "all accessible" can be arbitrarily large, so scaling
            blindly would be an unbounded latency/cost regression for the one
            scope shape this function cannot see the size of.

    Returns:
        ``base`` unchanged for an unbounded or empty scope; otherwise
        ``per_file * scope_size``, floored at ``base`` and capped at
        :data:`SCOPE_AWARE_POOL_CEILING`.
    """
    if not scope_size or scope_size <= 0:
        return base
    return max(base, min(per_file * scope_size, SCOPE_AWARE_POOL_CEILING))


def _hit_to_chunk(hit: dict[str, Any]) -> ChunkHit | None:
    source = hit.get("_source") or {}
    file_uuid = source.get("file_uuid")
    content = source.get("content")
    if not file_uuid or not content:
        return None
    return ChunkHit(
        file_uuid=str(file_uuid),
        file_id=int(source.get("file_id") or 0),
        chunk_index=int(source.get("chunk_index") or 0),
        content=str(content),
        title=str(source.get("title") or ""),
        speaker=source.get("speaker"),
        start_time=float(source.get("start_time") or 0.0),
        end_time=source.get("end_time"),
        score=float(hit.get("_score") or 0.0),
        language=str(source.get("language") or ""),
    )


def _build_body(
    query: str,
    filters: list[dict[str, Any]],
    size: int,
    use_neural: bool,
    model_id: str | None,
    service: HybridSearchService,
    search_mode: str = "hybrid",
    text_fields: list[str] | None = None,
    *,
    space: SpaceHandle,
) -> dict[str, Any]:
    """Build the retrieval body for the requested mode.

    The three modes are genuinely different queries, which is what makes the
    user-facing selector meaningful:

    * ``keyword``  — BM25 only. Exact words, no embedding.
    * ``semantic`` — the neural (vector) leg only. Finds passages that mean the
      same thing in different words, at the cost of missing rare literal terms
      like a product code the model never learned.
    * ``hybrid``   — both, fused with RRF. The default, and the right answer
      almost always.

    Args:
        text_fields: The BM25 field list for the text leg. ``None`` (the default)
            queries :data:`_DEFAULT_TEXT_FIELDS` — this module's historical,
            unboosted field list — so an ordinary caller's query body is
            unchanged. A non-``None`` value (see :func:`resolve_text_field_preset`)
            overrides it entirely; it is never merged with the default.
        filters: OpenSearch filter clauses applied to the query.
        model_id: Deployed neural model id, or ``None`` when none is configured.
        query: The user's search query.
        search_mode: Retrieval mode: ``hybrid``, ``semantic`` or ``keyword``.
        service: The search service the query runs on.
        size: Number of results wanted.
        space: The embedding space (index family) the search targets.
        use_neural: Whether the neural (vector) leg runs.
    """
    text_query = service._build_text_query(query, text_fields or list(_DEFAULT_TEXT_FIELDS))
    source_fields = [
        "file_id",
        "file_uuid",
        "chunk_index",
        "content",
        "title",
        "speaker",
        "start_time",
        "end_time",
        "language",
    ]

    neural_clause = (
        semantic_clause(
            query, dynamic_rrf_window(size), space=space, model_id=model_id, filters=filters
        )
        if use_neural
        else None
    )
    if neural_clause is not None:
        if search_mode == "semantic":
            # Vector only — no BM25 leg, and therefore no RRF pipeline needed.
            return {
                "size": size,
                "query": {"bool": {"must": [neural_clause], "filter": filters}},
                "_source": source_fields,
                "track_total_hits": False,
            }

        return {
            "size": size,
            "query": {
                "hybrid": {
                    "queries": [
                        {"bool": {"must": [text_query], "filter": filters}},
                        {"bool": {"must": [neural_clause], "filter": filters}},
                    ]
                }
            },
            "_source": source_fields,
            "track_total_hits": False,
        }

    return {
        "size": size,
        "query": {"bool": {"must": [text_query], "filter": filters}},
        "_source": source_fields,
        "track_total_hits": False,
    }


def _is_fused(body: dict[str, Any]) -> bool:
    """Whether a retrieval body has two legs to fuse (a provider outage leaves one)."""
    return "hybrid" in body.get("query", {})


@retried_across_flip
@retried_across_swap
def retrieve_chunks(
    query: str,
    *,
    user_id: int,
    organization_id: int | None = None,
    file_uuids: list[str] | None = None,
    speakers: list[str] | None = None,
    size: int = 48,
    search_mode: str = "hybrid",
    fusion: FusionConfig | None = None,
    diagnostics: dict[str, Any] | None = None,
    text_fields: list[str] | None = None,
    exclude_file_uuids: list[str] | None = None,
) -> list[ChunkHit]:
    """Retrieve the best-matching transcript chunks for ``query``.

    Args:
        query: The (possibly rewritten) user question.
        user_id: Caller — enforced via the ``accessible_user_ids`` term.
        organization_id: Active tenant, or None for personal scope.
        file_uuids: Resolved scope. ``None`` means every accessible transcript;
            an empty list means nothing matches (a scope that resolved to no files).
        speakers: Restrict to chunks spoken by these display names. Exact, because
            chunks are speaker turns — one chunk is one person talking.
        size: Candidate pool size to return before reranking.
        exclude_file_uuids: Files left out IN THE QUERY (the caller's hidden files, issue #1102),
            so the pool still holds ``size`` chunks of the other files instead of losing some to a
            filter applied afterwards.
        search_mode: ``hybrid`` (BM25 + vector), ``semantic``, or ``keyword``.
        fusion: Hybrid fusion strategy for **this call** (#363). None uses the
            configured default. Chat fuses over ``dynamic_rrf_window(size)``
            while the search UI always fuses over 500, so an A/B here does not
            characterise ``/api/search`` and vice versa — measure both.
        diagnostics: Optional out-param. On any retrieval FAILURE (no client
            configured, or the search itself raising) this is set to
            ``{"retrieval_failed": True}`` so a caller holding an empty list can
            tell "the search backend was down" from "nothing matched" (issue
            #438's open half — the `no_context` warning could not yet say
            which). Left untouched — not even set to ``False`` — on every path
            that legitimately found nothing (blank query, an empty resolved
            scope, or a search that genuinely returned zero hits), so its
            ABSENCE is itself the "ordinary empty result" signal.
        text_fields: BM25 field override for the #506 no-stemmed-leg arm — see
            :func:`resolve_text_field_preset`. ``None`` (the default) queries
            this module's historical field list, unchanged. ⚠️ A caller that
            wraps this function in a response cache (chat's
            ``retrieval_cache.cache_key``) MUST fold the resolved preset into
            its cache key, or two arms silently share one cached result.

    Returns:
        Chunk hits in provider-ranked order; empty on any retrieval failure —
        chat degrades to a context-free answer rather than erroring out.
    """
    clean = (query or "").strip()
    if not clean:
        return []
    if file_uuids is not None and not file_uuids:
        logger.info("Chat retrieval skipped: scope resolved to zero files")
        return []

    client = get_opensearch_client()
    if not client:
        logger.warning("Chat retrieval unavailable: no OpenSearch client")
        if diagnostics is not None:
            diagnostics["retrieval_failed"] = True
        return []

    service = HybridSearchService()
    filters = service._build_filters(
        user_id,
        speakers or None,
        None,
        None,
        None,
        organization_id=organization_id,
        file_uuids=file_uuids,
        exclude_file_uuids=exclude_file_uuids,
    )

    space = resolve(organization_id)
    _, use_neural, use_neural_query = service._generate_query_embedding(clean, search_mode, space)
    model_id = service._model_id_for(space) if use_neural_query else None
    body = _build_body(
        clean,
        filters,
        size,
        use_neural_query,
        model_id,
        service,
        search_mode,
        text_fields=text_fields,
        space=space,
    )

    params = {}
    # The fusion pipeline fuses the two legs of a hybrid query. A semantic-only or
    # BM25-only body has one leg, so applying it would be meaningless work. Read off the
    # body, not the inputs: a provider outage leaves a BM25-only body (#1232).
    if _is_fused(body):
        params["search_pipeline"] = ensure_fusion_pipeline(fusion)

    try:
        response = client.search(index=space.read_alias, body=body, params=params or None)
    except OpenSearchException as exc:  # retrieval failure must not break chat
        logger.warning(f"Chat chunk retrieval failed: {exc}", exc_info=True)
        if diagnostics is not None:
            diagnostics["retrieval_failed"] = True
        return []

    hits = response.get("hits", {}).get("hits", [])
    chunks = [chunk for chunk in (_hit_to_chunk(h) for h in hits) if chunk is not None]
    logger.info(
        "Chat retrieval: %d chunks (mode=%s, neural=%s, scope=%s files, speakers=%s)",
        len(chunks),
        search_mode,
        bool(model_id),
        "all" if file_uuids is None else len(file_uuids),
        len(speakers) if speakers else "any",
    )
    return chunks


def _digest_hit_to_chunk(hit: dict[str, Any]) -> ChunkHit | None:
    """A digest document as a :class:`ChunkHit`, carrying its real timestamps.

    Addendum **G7**: a digest indexed with ``start_time=0`` would deep-link a
    citation to ``0:00``, which is a plausible-looking wrong answer. The
    extractive digest already paid for real section timestamps, so they are read
    here rather than re-derived per citation.

    ``speaker`` is left unset on purpose. A digest is not attributable to one
    person, and inventing an attribution is exactly the merge base rule 5
    forbids.
    """
    source = hit.get("_source") or {}
    file_uuid = source.get("file_uuid")
    content = source.get("content")
    section = source.get("digest_section")
    if not file_uuid or not content or section is None:
        return None
    return ChunkHit(
        file_uuid=str(file_uuid),
        file_id=int(source.get("file_id") or 0),
        chunk_index=int(source.get("chunk_index") or 0),
        content=str(content),
        title=str(source.get("title") or ""),
        speaker=None,
        start_time=float(source.get("start_time") or 0.0),
        end_time=source.get("end_time"),
        score=float(hit.get("_score") or 0.0),
        language=str(source.get("language") or ""),
        digest_section=int(section),
    )


@retried_across_flip
@retried_across_swap
def retrieve_digests(
    query: str,
    *,
    user_id: int,
    organization_id: int | None = None,
    file_uuids: list[str] | None = None,
    size: int = 12,
    search_mode: str = "hybrid",
    fusion: FusionConfig | None = None,
    text_fields: list[str] | None = None,
    diagnostics: dict[str, Any] | None = None,
    exclude_file_uuids: list[str] | None = None,
) -> list[ChunkHit]:
    """Retrieve digest-plane documents for ``query`` (#403 Stage 4).

    **A separate query, never fused with the chunk leg.** Route, don't fuse: a
    55-word digest section and a 200-word speaker turn have different length
    distributions, and RRF over a mixed pool ranks by an artefact of that
    difference rather than by relevance. The caller combines the two result
    lists; OpenSearch never sees them together.

    There is deliberately **no speaker parameter**. A digest document carries no
    single-valued ``speaker`` field at all, and its ``speakers`` array goes stale
    after a rename until the next reindex (``rename_propagation_task`` rewrites
    the chunk plane only), so a speaker-scoped digest query would silently drop
    the renamed speaker's material. The router removes the digest tier when a
    speaker filter is active; this signature makes that impossible to undo by
    accident.

    Args:
        query: The (possibly rewritten) user question.
        user_id: Caller — enforced via ``accessible_user_ids``.
        organization_id: Active tenant, or None for personal scope.
        file_uuids: Resolved scope. ``None`` = every accessible transcript; an
            empty list matches nothing.
        size: How many digest sections to return.
        exclude_file_uuids: Files left out in the query, as for :func:`retrieve_chunks`.
        search_mode: ``hybrid`` | ``semantic`` | ``keyword``.
        fusion: Hybrid fusion strategy for **this call** (#363); None uses the
            configured default. Threaded separately from ``retrieve_chunks``
            because the two legs are routed, never fused together — a sweep may
            legitimately want a different strategy on each.
        text_fields: Same #506 BM25 field override as :func:`retrieve_chunks` —
            see that parameter's docstring, including the response-cache warning.

        diagnostics: Optional out-param, the digest twin of ``retrieve_chunks``'s. On a
            retrieval FAILURE (no client, or the search raising) it is set to
            ``{"digest_retrieval_failed": True}``, so a caller holding an empty list can
            tell "the digest leg was down" from "no digest matched". Left untouched on
            every path that legitimately found nothing.

    Returns:
        Digest hits in provider-ranked order; empty on any failure, so a broken
        digest leg degrades the answer rather than breaking the turn.
    """
    from app.services.ingest_artifacts.index_mapping import digest_plane_clause

    clean = (query or "").strip()
    if not clean:
        return []
    if file_uuids is not None and not file_uuids:
        return []

    client = get_opensearch_client()
    if not client:
        if diagnostics is not None:
            diagnostics["digest_retrieval_failed"] = True
        return []

    service = HybridSearchService()
    filters = service._build_filters(
        user_id,
        None,
        None,
        None,
        None,
        organization_id=organization_id,
        file_uuids=file_uuids,
        exclude_file_uuids=exclude_file_uuids,
    )
    # `_build_filters` hard-codes the CHUNK plane (that is its job for every
    # other reader). Swap that one clause rather than forking the function, so
    # the access gate and the tenant gate stay in exactly one place.
    from app.services.ingest_artifacts.index_mapping import chunk_plane_clause

    chunk_clause = chunk_plane_clause()
    filters = [f for f in filters if f != chunk_clause]
    filters.append(digest_plane_clause())

    space = resolve(organization_id)
    _, _use_neural, use_neural_query = service._generate_query_embedding(clean, search_mode, space)
    model_id = service._model_id_for(space) if use_neural_query else None
    body = _build_body(
        clean,
        filters,
        size,
        use_neural_query,
        model_id,
        service,
        search_mode,
        text_fields=text_fields,
        space=space,
    )
    body["_source"] = [*body["_source"], "digest_section"]

    params = {}
    if _is_fused(body):
        params["search_pipeline"] = ensure_fusion_pipeline(fusion)

    try:
        response = client.search(index=space.read_alias, body=body, params=params or None)
    except OpenSearchException as exc:  # a failed digest leg must not break chat
        logger.warning(f"Chat digest retrieval failed: {exc}", exc_info=True)
        if diagnostics is not None:
            diagnostics["digest_retrieval_failed"] = True
        return []

    hits = response.get("hits", {}).get("hits", [])
    digests = [d for d in (_digest_hit_to_chunk(h) for h in hits) if d is not None]
    logger.info("Chat digest retrieval: %d sections (mode=%s)", len(digests), search_mode)
    return digests


def diversity_sample(
    hits: list[ChunkHit],
    *,
    max_per_file: int,
    cap: int,
    min_file_score: float | None = None,
    exempt_file_uuids: frozenset[str] = frozenset(),
) -> list[ChunkHit]:
    """Round-robin across files so one long recording can't crowd out the rest.

    Chatting across several transcripts is the point of the feature; a purely
    score-ordered top-N regularly returns every chunk from the single longest
    file. Files are visited in order of their best-scoring chunk, taking one
    chunk each pass, which preserves "best file first" while guaranteeing the
    other selected files are represented.

    ⚠️ Issue #975 follow-up: this round-robin gives EVERY distinct file in
    ``hits`` one chunk in the first pass, regardless of how weak that file's match is.
    That is harmless at the small scope (~4 files) this was designed for — every
    file in scope is plausibly relevant. It stops being harmless once the caller
    widens the candidate pool for a large scope (:func:`scope_aware_pool_size`):
    a corpus with shared vocabulary across recordings (e.g. a meeting corpus)
    puts SOME chunk from nearly every file somewhere in a 400+-candidate pool,
    and the first pass alone then burns the whole ``cap`` on one chunk each from dozens
    of barely-related files — measured on a genuine single-file "needle" question
    at 41-file scope: files represented went from a correct 1-2 to a diluted 30+,
    each contributing exactly one weak chunk. ``min_file_score`` is the fix:
    excluding a file before it ever enters ``file_order`` (not merely
    de-prioritizing it) is what keeps the first pass from being spent on it.

    Args:
        hits: Retrieved chunks in score order.
        max_per_file: Ceiling on chunks contributed by any one file.
        cap: Total chunks to return.
        min_file_score: When given, a file is excluded ENTIRELY — not merely
            visited later — unless its best (first-seen) hit's ``score`` is
            strictly greater than this floor. ``None`` (the default) preserves
            the original unfiltered behaviour for every existing caller. The
            caller is responsible for the floor being on the same scale as
            ``hits[*].score`` — see ``chat/retrieval.py``, which passes ``0.0``
            (a cross-encoder decision boundary when reranking ran, a harmless
            no-op against the always-positive RRF/hybrid score when it did
            not) ONLY when the pool was actually widened past the admin's
            configured floor, so the small-scope case this function's
            defaults were tuned against is untouched.
        exempt_file_uuids: Files that bypass ``min_file_score``. Issue #990: a
            file the speaker-focus leg deliberately targeted must not be vetoed
            by a cross-encoder score computed for a vague question, or the leg
            cannot change the outcome. Empty (the default) exempts nothing.

    Returns:
        Re-ordered subset of ``hits``, at most ``cap`` long.
    """
    if not hits:
        return []

    by_file: dict[str, list[ChunkHit]] = {}
    for hit in hits:
        by_file.setdefault(hit.file_uuid, []).append(hit)

    # File order = best chunk each file achieved (hits arrive score-ordered, so
    # first-seen is best-seen). A file whose best score doesn't clear the floor
    # never enters this list at all, so it competes for none of `cap`.
    file_order = [
        file_uuid
        for file_uuid, chunks in by_file.items()
        if min_file_score is None
        or file_uuid in exempt_file_uuids
        or chunks[0].score > min_file_score
    ]

    selected: list[ChunkHit] = []
    for round_index in range(max_per_file):
        for file_uuid in file_order:
            chunks = by_file[file_uuid]
            if round_index < len(chunks):
                selected.append(chunks[round_index])
                if len(selected) >= cap:
                    return selected
    return selected


__all__ = [
    "ChunkHit",
    "SCOPE_AWARE_POOL_CEILING",
    "diversity_sample",
    "dynamic_rrf_window",
    "resolve_text_field_preset",
    "retrieve_chunks",
    "retrieve_digests",
    "scope_aware_pool_size",
]
