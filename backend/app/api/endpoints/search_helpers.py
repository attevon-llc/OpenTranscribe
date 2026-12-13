"""Shared helpers for the search query endpoints (response shaping, source counts,
quarantine post-filter, summary-plane payload)."""

import copy
import logging
from datetime import datetime
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.redaction_config import EffectiveRedactionConfig
from app.schemas.search import RESULT_TYPE_TO_SOURCES
from app.schemas.search import SEARCH_RESULT_TYPES
from app.schemas.search import SEARCH_SOURCES
from app.services.collection_visibility import collections_on_files
from app.services.file_availability import unavailable_among
from app.services.file_availability import unavailable_list_exempt
from app.services.request_context import RequestContext
from app.services.search.query_syntax_apply import apply_query_syntax
from app.services.search.search_types import SearchResponse

logger = logging.getLogger(__name__)


def apply_syntax_or_400(
    db: Session, ctx: RequestContext, q: str, filter_kwargs: dict[str, Any]
) -> tuple[str, dict[str, Any], list[str]]:
    """Parse the query's operators into filters; an invalid operator value is a fixed-key 400.

    The one parse every search read uses (``/search``, ``/count``, ``/occurrences``), so a
    query means the same thing on the results page, in the find bar and in the match list.

    Raises:
        QuerySyntaxError: An invalid operator value; a 400 domain error whose detail is
            ``{"code": <fixed i18n key>, "operator": <operator name>}``.
    """
    return apply_query_syntax(
        db,
        user_id=ctx.user.id,
        organization_id=ctx.org_id,
        q=q,
        filter_kwargs=filter_kwargs,
    )


def _search_response_to_schema(response: SearchResponse) -> dict[str, Any]:
    """Convert HybridSearchService response to serializable dict.

    Carries an ``embedding_warning`` when the index is a PROVEN mix of two
    embedding models (#437). Until this, the mixed verdict had three readers —
    the status endpoint, the model-switch response and a beat-task log — and none
    of them is the person reading the results, so a mixed index went on ranking
    two incomparable vector populations against each other in silence. The
    advisory is deployment-level and TTL-cached (see
    ``embedding_provenance.search_provenance_advisory``), so an ordinary search
    pays nothing and the key is absent in the healthy case.
    """
    from app.services.search.embedding_provenance import search_provenance_advisory

    advisory = search_provenance_advisory()
    return {
        **({"embedding_warning": advisory} if advisory else {}),
        "query": response.query,
        "results": [
            {
                "file_uuid": hit.file_uuid,
                "file_id": hit.file_id,
                "title": hit.title,
                "speakers": hit.speakers,
                "tags": hit.tags,
                "upload_time": hit.upload_time,
                "language": hit.language,
                "content_type": hit.content_type,
                "relevance_score": hit.relevance_score,
                "occurrences": [
                    {
                        "snippet": occ.snippet,
                        "speaker": occ.speaker,
                        "speaker_highlighted": occ.speaker_highlighted,
                        "start_time": occ.start_time,
                        "end_time": occ.end_time,
                        "chunk_index": occ.chunk_index,
                        "score": occ.score,
                        "match_type": occ.match_type,
                        "has_keyword_match": occ.has_keyword_match,
                        "highlight_type": occ.highlight_type,
                    }
                    for occ in hit.occurrences
                ],
                "total_occurrences": hit.total_occurrences,
                "title_highlighted": hit.title_highlighted,
                "keyword_occurrences": hit.keyword_occurrences,
                "semantic_only": hit.semantic_only,
                "semantic_confidence": hit.semantic_confidence,
                "match_sources": hit.match_sources,
                "relevance_percent": hit.relevance_percent,
                "duration": hit.duration,
                "file_size": hit.file_size,
                "semantic_occurrences": hit.semantic_occurrences,
                "has_both_match_types": hit.has_both_match_types,
            }
            for hit in response.results
        ],
        "total_results": response.total_results,
        "total_files": response.total_files,
        "total_files_estimated": response.total_files_estimated,
        "reachable_files": response.reachable_files,
        "results_capped": response.results_capped,
        "page": response.page,
        "page_size": response.page_size,
        "total_pages": response.total_pages,
        "search_time_ms": response.search_time_ms,
        "filters_applied": response.filters_applied,
        "search_mode": getattr(response, "search_mode", "hybrid"),
    }


def _attach_visible_collections(
    db: Session, ctx: RequestContext, hits: list[dict[str, Any]]
) -> None:
    """Add ``collections`` (``uuid`` + ``name``) to each hit, for the whole page in one batch.

    Per caller, after the search response was copied into ``hits``, so one user's
    collections never reach another user's page.
    """
    by_file = collections_on_files(
        db,
        [hit["file_id"] for hit in hits if hit.get("file_id")],
        ctx.user.id,
        organization_id=ctx.org_id,
    )
    for hit in hits:
        hit["collections"] = [
            {"uuid": str(collection.uuid), "name": collection.name}
            for collection in by_file.get(hit.get("file_id") or 0, [])
        ]


def _require_iso_date_bounds(**bounds: str | None) -> None:
    """400 on an unparseable date bound, for both search legs.

    OpenSearch would otherwise fail the query and the leg would degrade to an empty page,
    which reads as "nothing matched" rather than "your filter was invalid".
    """
    for name, bound in bounds.items():
        if bound is None:
            continue
        try:
            datetime.fromisoformat(bound)
        except ValueError:
            raise HTTPException(
                status_code=400, detail=f"{name} must be an ISO 8601 date or datetime"
            ) from None


def _source_counts(
    ctx: RequestContext,
    q: str,
    **filter_kwargs: Any,
) -> dict[str, int | None]:
    """Corpus-wide per-source match counts for the toggle pills (issue #760).

    OpenSearch only, and so it takes no session: the handler calls it after releasing
    the request transaction (concurrency audit F4). The filter clauses it builds read their
    two Postgres lookups in short sessions of their own (``SANCTIONED`` in
    ``test_request_paths_use_one_session.py``).

    Always computes all four, independent of which sources are selected — a
    disabled pill still shows what it would return. A failed count is
    ``None``, never ``0``: "0 matches" and "the count failed" must never be
    indistinguishable (the same #817 rule `search_match_count` follows).

    The summary count runs through the raw, UNMASKED `search_summary_plane`
    call (page_size=1, hits discarded) rather than through
    `_summary_search_payload`/`search_summaries` — counting must never pay
    (or depend on) a Presidio pass, or a masking outage would also blank the
    Summary pill's count, which is exactly the failure §6 exists to avoid.
    """
    from app.services.search.hybrid_search_service import HybridSearchService
    from app.services.search.search_types import SearchCountUnavailableError

    service = HybridSearchService()
    counts: dict[str, int | None] = {
        "content": None,
        "title": None,
        "speaker": None,
        "summary": None,
    }

    for source, fields in (
        ("content", ["content", "content.exact"]),
        ("title", ["title"]),
        ("speaker", ["speaker"]),
    ):
        try:
            counts[source] = service.count_matches(
                q,
                user_id=ctx.user.id,
                organization_id=ctx.org_id,
                is_admin=unavailable_list_exempt(ctx.bypass),
                fields=fields,
                count_files=True,
                **filter_kwargs,
            )
        except SearchCountUnavailableError:
            logger.warning("source_counts: %s count unavailable", source)

    try:
        _hits, total = service.search_summary_plane(
            q,
            ctx.user.id,
            organization_id=ctx.org_id,
            page=1,
            page_size=1,
            include_quarantined=unavailable_list_exempt(ctx.bypass),
            **filter_kwargs,
        )
        counts["summary"] = total
    except Exception:  # best-effort count, never a hard failure
        logger.warning("source_counts: summary count unavailable", exc_info=True)

    return counts


def _drop_quarantined_search_hits(
    db: Session,
    response: Any,
    *,
    include_quarantined: bool = False,
    hidden_uuids: frozenset[str] = frozenset(),
) -> Any:
    """Remove unavailable files, and the caller's hidden ones, from a search response.

    Trashed files always go; quarantined ones stay only with ``include_quarantined`` (the
    reviewer's list exemption, ``unavailable_list_exempt``). ``hidden_uuids`` (issue #1102)
    is the belt behind the query's own exclusion of the caller's hidden files.

    The hidden files 404 on detail/stream anyway (the per-resource gate), so this
    just keeps them out of the result list/snippets too — the search-snippet
    redaction surface for takedowns.

    Returns a shallow COPY of ``response`` with the quarantined hits dropped and
    totals decremented — it must never mutate the object passed in. This mattered
    most while ``search()`` could hand back a process-local cache hit by reference
    (that cache is gone, concurrency audit L8), where an in-place trim mutated the
    shared entry for every later request; it stays a rule because the caller owns
    the response. Callers must use the returned value; the input is left exactly
    as ``search()`` produced it.
    """
    hits = getattr(response, "results", None) or []
    if not hits:
        return response
    quarantined = unavailable_among(
        db, (getattr(h, "file_uuid", None) for h in hits), include_quarantined=include_quarantined
    )
    quarantined |= {str(h.file_uuid) for h in hits if str(h.file_uuid) in hidden_uuids}
    if not quarantined:
        return response
    kept = [h for h in hits if str(h.file_uuid) not in quarantined]
    removed = len(hits) - len(kept)
    response = copy.copy(response)
    response.results = kept
    # Keep the reported totals consistent with the trimmed page.
    if hasattr(response, "total_results"):
        response.total_results = max(0, int(getattr(response, "total_results", 0)) - removed)
    if hasattr(response, "total_files"):
        response.total_files = max(0, int(getattr(response, "total_files", 0)) - removed)
    if hasattr(response, "reachable_files"):
        response.reachable_files = min(int(response.reachable_files), response.total_files)
    return response


def _summary_search_payload(
    redaction_cfg: EffectiveRedactionConfig,
    ctx: RequestContext,
    q: str,
    page: int,
    page_size: int,
    db: Session,
    *,
    speakers: list[str] | None = None,
    tags: list[str] | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    file_type: list[str] | None = None,
    collection_id: int | None = None,
    min_duration: float | None = None,
    max_duration: float | None = None,
    min_file_size: int | None = None,
    max_file_size: int | None = None,
    language: str | None = None,
    title_filter: str | None = None,
    file_uuid: str | None = None,
    exclude_file_uuids: list[str] | None = None,
) -> dict[str, Any]:
    r"""Build the ``summary_results``/``summary_total`` pair for issue #462, #963.

    ``redaction_cfg`` is the caller's policy, resolved by the handler BEFORE it releases
    the request transaction; this function makes only the OpenSearch round trip and the
    per-leaf masking. ``db`` is the request's session, lent to the filter builder for its
    Postgres reads (a collection's members, the readable collections); it is never opened
    here, so the leg sees what the request sees (concurrency audit F4).

    Since #963 this queries the OpenSearch summary plane
    (``services/search/summary_search.search_summaries`` ->
    ``HybridSearchService.search_summary_plane``), not Postgres full-text
    search — see that module's docstring for the design. The filter kwargs
    below are forwarded verbatim into the SAME filter builder the transcript
    leg uses (`HybridSearchService._build_filters`), closing #831's whole
    defect class (one builder, not two).

    ⚠️ Deliberately UNCACHED — do not "finish the job" by adding a response
    cache here (issue #822's plan named this as a possible follow-up and it was
    rejected; the transcript leg's own response cache was later removed too,
    concurrency audit L8). A cached page is a cached
    verdict: this payload's shape already depends on the caller's redaction
    policy AND on quarantine state, and re-serving a page for
    its TTL after a file is quarantined would reopen #818 — a taken-down summary
    still readable, from cache, for the whole TTL. A summary cache would need a
    per-read quarantine re-check (as `_drop_quarantined_search_hits` does for the
    transcript leg), which is exactly the round trip a cache exists to avoid. Not worth it for a corpus this small
    (one JSONB blob per file, per `search_summaries`' own docstring).

    **The same argument covers ACCESS, not only takedown.** Both authorities on
    this surface — `get_accessible_file_ids_subquery` and `exclude_unavailable`
    — are PRE-filters inside the query (#818 moved quarantine there so `total`
    and the page offsets stay honest). A pre-filter's verdict is therefore baked
    into the page, with no post-filter left downstream to re-apply it: unlike
    the transcript leg, there is nothing here that a cached page would still be
    re-checked by. Both authorities are time-varying by design, and neither is a
    property of the query text a key would be built from.

    ⚠️ **And the obvious key does not close it.** Keying on the chat corpus
    version (`chat.retrieval_cache.corpus_version`, what the removed transcript
    cache used) is the natural move — and it genuinely does cover
    the takedown case (`takedown_service.quarantine_file`/`release_file` both
    call `bump_corpus_version`). It is now bumped by exactly FOUR things, and
    those are all of them: chunk-plane indexing writes
    (`chat.retrieval_cache.bump_corpus_version`, from
    `index_transcript_chunks` and rename propagation), quarantine, release, and
    — as of the share-revocation cache-invalidation fix — an ACL rewrite via
    `tasks.search_file_field_tasks.update_file_access_index` (the single call site
    every collection-share grant/revocation and group-membership change
    dispatches through). A **summary regeneration** (`tasks/summarization.py`,
    which rewrites the very `media_file.summary_data` this leg reads) still
    bumps nothing. So a corpus-version-keyed cache would still keep serving the
    pre-regeneration summary for the rest of its TTL — while
    *reading* as though it were invalidated — even though the share-revocation
    half of this concern is now closed. Verify that call-site list before
    reconsidering (`rg 'bump_corpus_version\(\)' backend/app`); a cache here
    still needs a summary-regeneration invalidation signal that does not yet
    exist.

    Access control (since #963) is the OpenSearch-side ``accessible_user_ids``
    denormalized copy — the SAME authority and the SAME query
    (``HybridSearchService._build_filters``) the transcript leg uses — applied
    inside ``search_summaries`` -> ``search_summary_plane`` itself; this
    function does not re-derive visibility.

    Masking uses the REQUESTING user's policy (the read-surface rule from #85,
    the same subject the summary-detail endpoint already resolves) and fails
    CLOSED: a detector outage feeding one of the caller's enabled categories
    withholds these results with a 503 rather than serving an unmasked
    summary. Masking runs per-leaf, on each leaf actually RETURNED, before any
    snippet is extracted — see ``services/search/summary_search.py`` and
    ``redaction/summary_redaction.py`` for why batching leaks repeated names,
    and for why only the returned leaves are examined (issue #822).

    Quarantine is excluded INSIDE ``search_summary_plane`` through the
    ``availability`` field the takedown action stamps (a PRE-filter), so
    ``summary_total`` and the page offsets are consistent with what is
    returned. This function used to post-filter the hit list here; that left
    the count disclosing a taken-down file whose hit fell outside the
    requested page (#818).

    The date/tag/collection/… filter kwargs go the same way and for the same
    reason — into ``search_summary_plane``'s own query, never a pass over the
    returned hits. Applying them here instead would leave ``summary_total``
    counting files the page had just removed, which is the #818 shape
    exactly.
    """
    from app.services.redaction.summary_redaction import SummaryMaskingUnavailableError
    from app.services.search.summary_search import search_summaries

    try:
        result = search_summaries(
            q,
            ctx.user.id,
            organization_id=ctx.org_id,
            page=page,
            page_size=page_size,
            redaction_cfg=redaction_cfg,
            db=db,
            include_quarantined=unavailable_list_exempt(ctx.bypass),
            speakers=speakers,
            tags=tags,
            date_from=date_from,
            date_to=date_to,
            file_type=file_type,
            collection_id=collection_id,
            min_duration=min_duration,
            max_duration=max_duration,
            min_file_size=min_file_size,
            max_file_size=max_file_size,
            language=language,
            title_filter=title_filter,
            file_uuid=file_uuid,
            exclude_file_uuids=exclude_file_uuids,
        )
    except SummaryMaskingUnavailableError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e

    return {
        "summary_results": [
            {
                "file_uuid": hit.file_uuid,
                "file_id": hit.file_id,
                "title": hit.title,
                "matches": [
                    {"key_path": m.key_path, "snippet": m.snippet, "score": m.score}
                    for m in hit.matches
                ],
            }
            for hit in result.results
        ],
        "summary_total": result.total,
    }


def _require_valid_sort_and_mode(sort_by: str, sort_order: str, search_mode: str) -> None:
    """400 on an unsupported ``sort_by``, ``sort_order`` or ``search_mode``."""
    valid_sort_fields = (
        "relevance",
        "upload_time",
        "completed_at",
        "filename",
        "duration",
        "file_size",
    )
    if sort_by not in valid_sort_fields:
        raise HTTPException(
            status_code=400,
            detail=f"sort_by must be one of: {', '.join(valid_sort_fields)}",
        )

    if sort_order not in ("asc", "desc"):
        raise HTTPException(status_code=400, detail="sort_order must be: asc or desc")

    if search_mode not in ("hybrid", "keyword"):
        raise HTTPException(status_code=400, detail="search_mode must be: hybrid or keyword")


def _resolve_source_set(sources: list[str] | None, result_type: str) -> tuple[bool, frozenset[str]]:
    """Resolve the requested result sources; ``(explicit_sources, source_set)``.

    Issue #760: ``sources`` wins outright over ``result_type`` when both are
    supplied (never merged). Omitting ``sources`` preserves the legacy
    ``result_type`` behavior, including its default.
    """
    explicit_sources = sources is not None
    if explicit_sources:
        if not sources or any(s not in SEARCH_SOURCES for s in sources):
            raise HTTPException(
                status_code=400,
                detail=f"sources must be one or more of: {', '.join(SEARCH_SOURCES)}",
            )
        return True, frozenset(sources)
    if result_type not in SEARCH_RESULT_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"result_type must be one of: {', '.join(SEARCH_RESULT_TYPES)}",
        )
    return False, RESULT_TYPE_TO_SOURCES[result_type]
