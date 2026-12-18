"""Search API endpoints with hybrid BM25 + vector search."""

import logging
import math
from typing import Any

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import Request
from fastapi import Response
from sqlalchemy.orm import Session

from app.api.deps_context import get_current_context
from app.api.endpoints.auth import get_current_active_user
from app.api.endpoints.search.search_helpers import _attach_visible_collections
from app.api.endpoints.search.search_helpers import _drop_quarantined_search_hits
from app.api.endpoints.search.search_helpers import _require_valid_sort_and_mode
from app.api.endpoints.search.search_helpers import _resolve_source_set
from app.api.endpoints.search.search_helpers import _search_response_to_schema
from app.api.endpoints.search.search_helpers import _source_counts
from app.api.endpoints.search.search_helpers import _summary_search_payload
from app.api.endpoints.search.search_helpers import apply_syntax_or_400
from app.api.endpoints.search.search_params import SearchFilterParams
from app.api.endpoints.search.search_params import resolve_filter_kwargs
from app.api.endpoints.search.search_params import search_filter_params
from app.api.rate_limit import get_search_rate_limit
from app.api.rate_limit import limiter
from app.api.rate_limit import user_or_ip_key
from app.core.constants.search import SEARCH_DEFAULT_PAGE_SIZE
from app.core.constants.search import SEARCH_DIDYOUMEAN_MAX_QUERY_CHARS
from app.core.constants.search import SEARCH_MAX_PAGE_SIZE
from app.core.exceptions import DomainError
from app.db.base import get_db
from app.models.user import User
from app.schemas.search import SearchCountResponse
from app.schemas.search_facets import SearchFacets
from app.services.access.request_context import RequestContext
from app.services.files.file_availability import unavailable_list_exempt
from app.services.files.hidden_media_service import hidden_uuids
from app.services.redaction.config import resolve_effective_config
from app.services.search.query_view import match_view

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("")
@limiter.limit(get_search_rate_limit(), key_func=user_or_ip_key)
def search_transcripts(
    *,
    request: Request,
    q: str = Query(..., min_length=1, description="Search query"),
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(
        SEARCH_DEFAULT_PAGE_SIZE, ge=1, le=SEARCH_MAX_PAGE_SIZE, description="Results per page"
    ),
    sort_by: str = Query(
        "relevance",
        description=(
            "Sort by: relevance, upload_time, completed_at, filename, duration, file_size. "
            "Note: completed_at uses upload_time for search results (completion time not indexed)."
        ),
    ),
    sort_order: str = Query("desc", description="Sort order: asc or desc"),
    search_mode: str = Query("hybrid", description="Search mode: hybrid or keyword"),
    result_type: str = Query(
        "transcripts",
        description=(
            "DEPRECATED — superseded by `sources` (issue #760). Which result "
            "group(s) to return: transcripts, summaries, or all. Defaults to "
            "transcripts for byte-identical behavior against existing callers. "
            "Ignored when `sources` is supplied."
        ),
    ),
    sources: list[str] | None = Query(
        None,
        description=(
            "Issue #760 — which result source(s) to search: content, title, "
            "speaker, summary (repeat the param for more than one, e.g. "
            "`sources=content&sources=title`). Wins over `result_type` when "
            "both are supplied. Omitting it entirely preserves `result_type`'s "
            "(or its own default's) byte-identical legacy behavior. An "
            "explicitly empty or unknown value is a 400."
        ),
    ),
    response: Response,
    filters: SearchFilterParams = Depends(search_filter_params),
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
    _active: User = Depends(get_current_active_user),  # preserve the is_active gate
) -> dict[str, Any]:
    """Google-style hybrid search across all transcripts.

    Returns results grouped by file with timestamped occurrences.
    Uses BM25 + vector search with Reciprocal Rank Fusion (RRF).

    Args:
        q: Search query text.
        page: Page number (1-indexed).
        page_size: Number of results per page.
        speakers: Optional speaker name filters.
        tags: Optional tag filters.
        date_from: Optional start date filter.
        date_to: Optional end date filter.
        sort_by: Sort field - relevance, upload_time, completed_at, filename, duration, file_size.
        sort_order: Sort direction - asc or desc.
        ctx: Request context (user, tenant and role).
        db: Database session.
        filters: Shared search filter parameters.
        request: The incoming request.
        response: The outgoing response, for headers and cookies.
        result_type: Deprecated; superseded by ``sources`` (issue #760).
        search_mode: Search mode: hybrid or keyword.
        sources: Which result sources to search; wins over ``result_type`` when both are supplied.

    Returns:
        Search results grouped by file with highlighted snippets.

    Notes:
        - Results are sorted in unified order by the requested field. RRF scores
          already combine both keyword and semantic signals.
        - Sorting by 'completed_at' uses upload_time as a fallback since the completion
          timestamp is not indexed in the search layer.
        - **Rate-limited** (issue #904), keyed per-user: ``RATE_LIMIT_SEARCH_PER_MINUTE``
          (default 30/minute) — this route can burn ~2s of Presidio snippet masking
          per call. ``/count`` and ``/suggestions`` are deliberately NOT limited: they
          are per-keystroke polls by design (``TranscriptSearch.svelte``,
          ``SearchAutocomplete.svelte``), built to be cheap
          (see ``search_match_count``'s docstring), already quarantine-hardened by
          issue #817. A 30/min cap on either would break the find bar.
    """
    _require_valid_sort_and_mode(sort_by, sort_order, search_mode)

    # Issue #760: `sources` wins outright over `result_type` when both are
    # supplied (never merged — two inputs that combine are one undebuggable
    # input). Omitting `sources` entirely preserves the legacy `result_type`
    # behavior byte-for-byte, including its default.
    explicit_sources, source_set = _resolve_source_set(sources, result_type)

    # The caller's hidden files (issue #1102) leave every leg's query, count and pill, except
    # when the request is scoped to one file the caller picked: hide is not access control.
    hidden = [] if filters.file_uuid else hidden_uuids(db, ctx.user.id)
    include_quarantined = unavailable_list_exempt(ctx.bypass)

    # OR-union (issue #760, J-760-10): a file matches if it matches ANY
    # selected source. The transcript leg and the summary leg are two
    # independent OpenSearch queries (§PC5 — content/title/speaker are FIELD
    # selectors on the transcript leg's one query, `summary` is a whole
    # separate leg); their result sets are returned side by side, never
    # AND-intersected against each other.
    want_transcripts = bool(source_set & {"content", "title", "speaker"})
    want_summaries = "summary" in source_set
    transcript_sources = source_set - {"summary"}
    # Every leg filters by the RESOLVED collection id (`resolve_filter_kwargs`).
    filter_kwargs: dict[str, Any] = {
        **resolve_filter_kwargs(db, ctx, filters),
        "exclude_file_uuids": hidden,
    }
    search_text, filter_kwargs, syntax_ignored = apply_syntax_or_400(db, ctx, q, filter_kwargs)
    redaction_cfg = (
        resolve_effective_config(db, ctx.user.id, organization_id=ctx.org_id)
        if want_summaries
        else None
    )

    # Concurrency audit F4: everything above is the Postgres read phase and returned plain
    # data. Release the request transaction before the OpenSearch round trips and the
    # snippet masking below; the post-filter at the end opens a second, short one.
    db.close()

    search_response = None
    if want_transcripts:
        from app.services.search.hybrid_search_service import HybridSearchService

        search_service = HybridSearchService()
        search_response = search_service.search(
            query=search_text,
            user_id=ctx.user.id,
            page=page,
            page_size=page_size,
            sort_by=sort_by,
            sort_order=sort_order,
            search_mode=search_mode,
            organization_id=ctx.org_id,
            sources=transcript_sources if explicit_sources else None,
            include_quarantined=include_quarantined,
            db=db,
            **filter_kwargs,
        )

    summary_payload: dict[str, Any] | None = None
    if redaction_cfg is not None:
        # The SPA sends every filter on every tab, so the summary leg has to
        # honour the same ones the transcript leg above just did — otherwise one
        # request's two legs disagree about which files the caller asked for
        # (issue #831). Since #963 both legs route through the SAME filter
        # builder (`HybridSearchService._build_filters`), so there is no
        # longer a second SQL predicate implementation to keep in sync.
        # `date_from`/`date_to` were validated as ISO 8601 above, then reach
        # OpenSearch as raw strings.
        try:
            # The handler makes the call, as for the transcript leg above: `db` is lent to
            # the filter builder, which ends its read transaction before OpenSearch.
            from app.services.redaction.summary_redaction import SummaryMaskingUnavailableError
            from app.services.search.summary_search import search_summaries

            try:
                summary_result = search_summaries(
                    search_text,
                    ctx.user.id,
                    organization_id=ctx.org_id,
                    page=page,
                    page_size=page_size,
                    redaction_cfg=redaction_cfg,
                    db=db,
                    include_quarantined=include_quarantined,
                    **filter_kwargs,
                )
            except SummaryMaskingUnavailableError as e:
                raise HTTPException(status_code=503, detail=str(e)) from e
            summary_payload = _summary_search_payload(summary_result)
        except (HTTPException, DomainError) as e:
            # Issue #760, §6: a masking outage must not blank the whole page
            # when more than one source was requested — only the summary leg
            # degrades. `_summary_search_payload` still raises a literal 503
            # for `SummaryMaskingUnavailableError`;
            # re-raise unchanged for a summary-ONLY request (nothing else to
            # show), degrade otherwise. Never "fail open" — this withholds
            # the summary results, it never serves them unmasked.
            if e.status_code == 503 and want_transcripts:
                summary_payload = {
                    "summary_results": [],
                    "summary_total": 0,
                    "summary_unavailable": "masking_unavailable",
                }
            else:
                raise

    # Issue #760: the per-source pill counts are computed ONLY when the caller explicitly
    # asked via `sources` — a legacy `result_type` request stays byte-identical (no new
    # keys, no extra cost).
    source_counts = _source_counts(ctx, search_text, **filter_kwargs) if explicit_sources else None

    if search_response is not None:
        # The query already excludes trashed and quarantined files through the index's
        # `availability` stamp; this page-sized post-filter (one IN query) is the backstop
        # for a document the stamp has not reached yet. An exempt reviewer keeps
        # quarantined hits; a trashed file is dropped for everyone. It and the collection
        # lookup below reopen `db` in a second, short transaction.
        search_response = _drop_quarantined_search_hits(
            db,
            search_response,
            include_quarantined=include_quarantined,
            hidden_uuids=frozenset(hidden),
        )

        payload = _search_response_to_schema(search_response)
        payload["query"] = q
        payload["query_match"] = match_view(search_text)
        if syntax_ignored:
            payload["filters_applied"] = {
                **payload["filters_applied"],
                "syntax_ignored": syntax_ignored,
            }
        _attach_visible_collections(
            db,
            ctx,
            payload["results"],
            {hit.file_uuid: hit.file_id for hit in search_response.results},
        )
    else:
        # Same shape a transcript-search response carries, with nothing found —
        # so a `summaries`-only caller still gets a well-formed SearchResponseSchema
        # and doesn't have to special-case an absent `results` key.
        payload = {
            "query": q,
            "query_match": match_view(search_text),
            "results": [],
            "total_results": 0,
            "total_files": 0,
            "total_files_estimated": False,
            "reachable_files": 0,
            "results_capped": False,
            "page": page,
            "page_size": page_size,
            "total_pages": 0,
            "search_time_ms": 0.0,
            "filters_applied": {},
            "search_mode": search_mode,
        }

    if summary_payload is not None:
        payload.update(summary_payload)
        # `total_pages` is the only paging signal the response carries, so it has
        # to reach the END OF EVERY LEG the request asked for.
        #
        # `summaries`-only: the transcript leg is what normally fills it and
        # never ran, so the placeholder built above left it hardcoded at 0 no
        # matter how many summary hits were found, and real pagination never
        # reached the client.
        #
        # `all` (issue #831 item 3): it was filled by the TRANSCRIPT leg alone,
        # from that leg's own `total_files`. Every summary page past the
        # transcript leg's last one was therefore unreachable — a client walking
        # 1..total_pages never asked for them, and those hits were silently
        # dropped. With zero transcript hits the transcript leg still reports
        # `max(1, …) == 1`, so a three-page summary result lost two thirds of
        # itself. The reverse direction was already correct and stays that way:
        # the summary leg's offset simply runs past its end and returns `[]`.
        #
        # ⚠️ There is deliberately NO single combined count, and this is not an
        # omission. `total_results`/`total_files` describe the transcript leg and
        # `summary_total` the summary leg; the two count different things
        # (transcript occurrences grouped by file, versus whole summaries), so
        # one merged number would have to misreport at least one of them. The
        # invariant that matters — and that the tests pin — is that each leg's
        # own total matches what that leg's pages actually walk, and that the
        # page count reaches the end of both. Nothing is interleaved into a
        # single ranked sequence either: an RRF fusion score and a `ts_rank` are
        # not on a common scale, so ordering them against each other would be a
        # fabricated ranking, not a combined one.
        summary_pages = math.ceil(payload.get("summary_total", 0) / page_size)
        if want_transcripts:
            payload["total_pages"] = max(int(payload.get("total_pages") or 0), summary_pages)
        else:
            payload["total_pages"] = summary_pages

    if source_counts is not None:
        payload["sources"] = sorted(source_set)
        payload["source_counts"] = source_counts

    return payload


@router.get("/count", response_model=SearchCountResponse)
def search_match_count(
    q: str = Query(..., min_length=1, description="Search query"),
    file_uuid: str | None = Query(None, description="Scope the count to a single file (its UUID)."),
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
    _active: User = Depends(get_current_active_user),  # preserve the is_active gate
) -> dict[str, Any]:
    """Lightweight transcript match-count for the in-page find bar.

    Returns ``{"total": N, "query": {"include": [...], "exclude": [...]}}``: the number of
    transcript chunks matching ``q`` (optionally within a single file), and what the parsed
    query looks for, so the find bar matches loaded text by the same rules the results page
    searched by (one parser, #1076 SQ-H). This is intentionally far cheaper than the full
    hybrid ``/search`` (no query embedding, RRF pipeline, snippets, or highlighting),
    so it stays fast under concurrent use: the find bar polls it as the user types to
    learn whether matches exist beyond the segments currently loaded in the browser.

    A ``file_uuid`` scope is resolved through the permission chokepoint BEFORE
    OpenSearch is ever touched (issue #817): without this, the endpoint answered
    a real chunk count for a file the caller could not otherwise see at all — a
    quarantined file, or one outside the caller's tenant — making the count a
    content oracle for exactly the recordings a takedown or the tenant gate
    exists to hide. The whole-corpus (no ``file_uuid``) case has no single
    resource to check permission against, so ``count_matches`` excludes
    quarantined files from the count itself instead.

    Raises:
        HTTPException: 404 from the permission chokepoint when ``file_uuid``
            names a file the caller cannot see (never 403); 503 when the count query failed.
    """
    from app.services.access.uuid_helpers import get_file_by_uuid_with_permission
    from app.services.search.hybrid_search_service import HybridSearchService
    from app.services.search.search_types import SearchCountUnavailableError

    if file_uuid:
        # Raises 404 on its own — the same chokepoint every other single-file read
        # surface uses, and it must run before any OpenSearch call this endpoint makes.
        # A file the caller cannot open answers like a missing one (#1213).
        get_file_by_uuid_with_permission(
            db,
            file_uuid,
            ctx.user.id,
            bypass=ctx.bypass,
            organization_id=ctx.org_id,
            conceal_inaccessible=True,
        )

    # A whole-corpus count leaves out the caller's hidden files (issue #1102); a count
    # inside one file the caller opened does not.
    hidden = None if file_uuid else hidden_uuids(db, ctx.user.id)
    count_text, count_filters, _ignored = apply_syntax_or_400(db, ctx, q, {})
    # Per-keystroke: release the request transaction before the OpenSearch count
    # (concurrency audit F4).
    db.close()

    service = HybridSearchService()
    try:
        total = service.count_matches(
            count_text,
            user_id=ctx.user.id,
            file_uuid=file_uuid,
            organization_id=ctx.org_id,
            is_admin=unavailable_list_exempt(ctx.bypass),
            exclude_file_uuids=hidden,
            db=db,
            **count_filters,
        )
    except SearchCountUnavailableError as e:
        # Literal 503; this module does not import `fastapi.status`.
        raise HTTPException(
            status_code=503,
            detail="Search is temporarily unavailable.",
        ) from e
    return {"total": total, "query": match_view(count_text)}


@router.get("/suggestions")
def search_suggestions(
    q: str = Query(..., min_length=2, description="Search prefix"),
    limit: int = Query(8, ge=1, le=20, description="Max suggestions"),
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
    _active: User = Depends(get_current_active_user),  # preserve the is_active gate
) -> list[dict[str, Any]]:
    """Auto-complete suggestions as user types.

    Returns ranked suggestions from title prefix matches,
    speaker name matches, and frequent content terms.

    Quarantined (DMCA/abuse takedown) and trashed files are excluded on BOTH the
    title and speaker legs inside ``HybridSearchService.get_suggestions`` itself
    (issue #817), through the ``availability`` field on their documents — the
    speaker-name leg carries no file linkage a post-filter here could check.

    Args:
        q: Search prefix text.
        limit: Maximum number of suggestions.
        ctx: Request context (user, tenant and role).
        db: Database session.

    Returns:
        List of suggestion items with type and text.
    """
    from app.services.search.hybrid_search_service import HybridSearchService

    hidden = hidden_uuids(db, ctx.user.id)
    # Per-keystroke: release the request transaction before OpenSearch (concurrency
    # audit F4).
    db.close()

    search_service = HybridSearchService()
    return search_service.get_suggestions(
        prefix=q,
        user_id=ctx.user.id,
        limit=limit,
        organization_id=ctx.org_id,
        is_admin=unavailable_list_exempt(ctx.bypass),
        exclude_file_uuids=hidden,
        db=db,
    )


@router.get("/did-you-mean")
def search_did_you_mean(
    q: str = Query(..., min_length=3, max_length=SEARCH_DIDYOUMEAN_MAX_QUERY_CHARS),
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
    _active: User = Depends(get_current_active_user),  # preserve the is_active gate
) -> dict[str, Any]:
    """A spelling correction the caller could actually find, never applied automatically.

    The suggester's ``collate`` re-runs each candidate under the caller's tenant, ACL,
    availability and hidden-file scope, so a term that exists only in files the caller cannot
    read is never offered (``services/search/did_you_mean.py``).

    Args:
        q: The query that found few or no results.
        ctx: Request context (user, tenant and role).
        db: Database session.

    Returns:
        ``{"suggestion": {"text", "highlighted"} | null}``.
    """
    from app.services.search.did_you_mean import get_did_you_mean

    hidden = hidden_uuids(db, ctx.user.id)
    db.close()  # release the request transaction before OpenSearch
    return {
        "suggestion": get_did_you_mean(
            q,
            ctx.user.id,
            organization_id=ctx.org_id,
            include_quarantined=unavailable_list_exempt(ctx.bypass),
            exclude_file_uuids=hidden,
            db=db,
        )
    }


@router.get("/facets", response_model=SearchFacets)
def get_search_facets(
    q: str = Query("", description="Search query; empty counts every visible file"),
    filters: SearchFilterParams = Depends(search_filter_params),
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
    _active: User = Depends(get_current_active_user),  # preserve the is_active gate
) -> dict[str, Any]:
    """File counts per facet for the current query and selections (multi-select).

    Takes the filter parameters of ``GET /api/search`` (one dependency parses both); a
    facet's counts ignore its own selection and apply every other. The counts come from the same scope the results use
    (tenant, ACL, trashed and quarantined files, hidden files), so a facet never counts a
    file the caller cannot see. Collection buckets the caller cannot see are dropped.

    Returns:
        Speakers, tags, languages, file types, collections and a monthly date histogram,
        each bucket carrying a distinct-file count.
    """
    from app.services.search.facet_collections import label_collection_buckets
    from app.services.search.hybrid_search_service import HybridSearchService

    filter_kwargs = resolve_filter_kwargs(db, ctx, filters)
    hidden = [] if filters.file_uuid else hidden_uuids(db, ctx.user.id)
    # The facet aggregation is an OpenSearch round trip: release the request transaction
    # first (concurrency audit F4); the collection names reopen a short one afterwards.
    db.close()

    facets = HybridSearchService().get_facets(
        q,
        user_id=ctx.user.id,
        organization_id=ctx.org_id,
        is_admin=unavailable_list_exempt(ctx.bypass),
        exclude_file_uuids=hidden,
        db=db,
        **filter_kwargs,
    )
    facets["collections"] = label_collection_buckets(
        db, ctx.user.id, ctx.org_id, facets["collections"]
    )
    return facets
