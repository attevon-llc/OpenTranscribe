"""Every match in one file, in time order, paged by a point-in-time cursor (#1076 SQ-P, 9.4).

The "Show all M matches in this file" list (plan section 7.3). A result card shows at most
``SEARCH_MAX_SNIPPETS_PER_FILE`` occurrences; this lists all of them without a cap and without
``from`` offsets (the repo's "cursor paging, never OFFSET" rule):

* the first page opens a point in time on the tenant's read alias
  (``space_routing.resolve(org).read_alias``) with ``keep_alive=1m``, so every later page reads
  the same frozen view of the index while the user pages;
* each page is ``search_after`` on ``(start_time, chunk_index)``, unique inside one file's
  chunk plane, so no match is shown twice or skipped at a page boundary;
* the page size plus one is fetched, so the last page is known when it is served: the PIT is
  closed then, not left to expire. A list abandoned midway expires by ``keep_alive``;
* the token the client gets is opaque and signed (``search_cursor``); a tampered one is a 400,
  an expired PIT a 410.

Scope and masking are the search page's own: ``_build_filters`` (tenant, ACL, availability,
chunk plane, the query's operators) on every page, the keyword body's fields and highlighter,
and ``_redact_snippets`` under the requesting user's policy before any snippet leaves.

``search.max_open_pit_context`` (default 300 per node) bounds open PITs; at 1 m each, that is
the ceiling on concurrently paging lists, and the route is rate-limited like ``/search``.

Docs: https://docs.opensearch.org/latest/search-plugins/searching-data/point-in-time/ ;
https://docs.opensearch.org/latest/api-reference/search-apis/point-in-time-api/ (create with
``keep_alive``, ``allow_partial_pit_creation``; delete with ``{"pit_id": [...]}``);
https://docs.opensearch.org/latest/search-plugins/searching-data/paginate/ (``search_after``).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from opensearchpy.exceptions import NotFoundError
from opensearchpy.exceptions import OpenSearchException
from sqlalchemy.orm import Session

from app.core.exceptions import ServiceUnavailableError
from app.services.opensearch_service import get_opensearch_client
from app.services.search.filters import _build_filters
from app.services.search.query_building import _build_highlight_fields
from app.services.search.query_building import _build_text_query
from app.services.search.query_building import _get_search_fields
from app.services.search.result_processing import _process_inner_hits
from app.services.search.search_cursor import ListCursor
from app.services.search.search_cursor import cursor_binding
from app.services.search.search_cursor import decode_cursor
from app.services.search.search_cursor import encode_cursor
from app.services.search.search_types import SearchHit
from app.services.search.search_types import SearchOccurrence
from app.services.search.search_types import SearchResponse
from app.services.search.snippet_redaction import _redact_snippets
from app.services.search.space_routing import resolve

logger = logging.getLogger(__name__)

PIT_KEEP_ALIVE = "1m"
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 100
_CONTENT = frozenset({"content"})
_SORT = [{"start_time": {"order": "asc"}}, {"chunk_index": {"order": "asc"}}]


class CursorExpiredError(RuntimeError):
    """The cursor's point in time expired (``keep_alive`` passed); the list must restart."""


@dataclass(frozen=True)
class OccurrencePage:
    """One page of a file's matches, in time order."""

    occurrences: list[SearchOccurrence]
    total: int
    next_cursor: str | None


def list_file_occurrences(
    query: str,
    *,
    user_id: int,
    file_uuid: str,
    organization_id: int | None,
    cursor: str | None = None,
    limit: int = DEFAULT_PAGE_SIZE,
    db: Session | None = None,
    **query_filters: Any,
) -> OccurrencePage:
    """One page of every chunk of ``file_uuid`` that matches ``query``.

    The caller has already resolved ``file_uuid`` through the permission chokepoint, as the
    find bar's count does, so the file-scoped filters keep its quarantined documents.

    Args:
        query: The parsed search text (``apply_query_syntax`` output).
        user_id: The requesting user: ACL scope, cursor binding and snippet policy.
        file_uuid: The one file listed.
        organization_id: The active tenant; its space's read alias holds the PIT.
        cursor: The previous page's ``next_cursor``; ``None`` starts the list.
        limit: Matches per page, 1 to :data:`MAX_PAGE_SIZE`.
        db: The request's session, for the Postgres reads of the filter clauses.
        **query_filters: Filters the query's operators produced (``speaker:`` ...).

    Raises:
        InvalidCursorError: the cursor is not one this server issued for this request (400).
        CursorExpiredError: its point in time expired (410).
        ServiceUnavailableError: OpenSearch is unreachable or the search failed (503).
    """
    limit = max(1, min(limit, MAX_PAGE_SIZE))
    binding = cursor_binding(user_id, organization_id, file_uuid, str(query))
    state = decode_cursor(cursor, binding) if cursor else None
    client = get_opensearch_client()
    if client is None:
        raise ServiceUnavailableError("Search is temporarily unavailable.")

    filters = _build_filters(
        user_id,
        query_filters.pop("speakers", None),
        query_filters.pop("tags", None),
        query_filters.pop("date_from", None),
        query_filters.pop("date_to", None),
        file_uuid=file_uuid,
        organization_id=organization_id,
        include_quarantined=True,
        db=db,
        **query_filters,
    )
    fields = _get_search_fields(False, use_exact=True, sources=_CONTENT)
    pit_id = state.pit_id if state else _open_pit(client, organization_id)
    body: dict[str, Any] = {
        "size": limit + 1,
        "query": {"bool": {"must": [_build_text_query(query, fields)], "filter": filters}},
        "sort": _SORT,
        "pit": {"id": pit_id, "keep_alive": PIT_KEEP_ALIVE},
        "highlight": {"fields": _build_highlight_fields(False, use_exact=True, sources=_CONTENT)},
        "_source": {"excludes": ["embedding"]},
        "track_total_hits": state is None,
    }
    if state is not None:
        body["search_after"] = list(state.after)
    response = _search_page(client, body, pit_id, opened=state is None)

    pit_id = response.get("pit_id") or pit_id
    hits = response.get("hits", {}).get("hits", [])
    total = state.total if state else _total(response)
    page, more = hits[:limit], len(hits) > limit
    next_cursor = None
    if more:
        last = page[-1]["sort"]
        next_cursor = encode_cursor(
            ListCursor(pit_id=pit_id, after=(float(last[0]), int(last[1])), total=total), binding
        )
    else:
        _close_pit(client, pit_id)
    return OccurrencePage(
        occurrences=_masked(page, query, user_id, organization_id, file_uuid, db),
        total=total,
        next_cursor=next_cursor,
    )


def _open_pit(client: Any, organization_id: int | None) -> str:
    try:
        created = client.create_pit(
            index=resolve(organization_id).read_alias,
            params={"keep_alive": PIT_KEEP_ALIVE, "allow_partial_pit_creation": "false"},
        )
    except OpenSearchException as exc:
        logger.warning("Opening a point in time for the in-file list failed: %s", exc)
        raise ServiceUnavailableError("Search is temporarily unavailable.") from exc
    return str(created["pit_id"])


def _search_page(client: Any, body: dict[str, Any], pit_id: str, *, opened: bool) -> Any:
    """Run one page; a PIT this call opened is closed again when the page fails."""
    try:
        return client.search(body=body)
    except NotFoundError as exc:
        if opened:
            raise ServiceUnavailableError("Search is temporarily unavailable.") from exc
        raise CursorExpiredError("The list's point in time expired.") from exc
    except OpenSearchException as exc:
        logger.warning("In-file list page failed: %s", exc)
        if opened:
            _close_pit(client, pit_id)
        raise ServiceUnavailableError("Search is temporarily unavailable.") from exc


def _close_pit(client: Any, pit_id: str) -> None:
    """Close the list's PIT at its end. A failure only logs: ``keep_alive`` expires it anyway."""
    try:
        client.delete_pit(body={"pit_id": [pit_id]})
    except OpenSearchException as exc:
        logger.warning("Closing the in-file list's point in time failed: %s", exc)


def _total(response: dict[str, Any]) -> int:
    total = response.get("hits", {}).get("total", 0)
    return int(total.get("value", 0)) if isinstance(total, dict) else int(total or 0)


def _masked(
    hits: list[dict[str, Any]],
    query: str,
    user_id: int,
    organization_id: int | None,
    file_uuid: str,
    db: Session | None,
) -> list[SearchOccurrence]:
    """The page's occurrences with snippets masked under the reader's policy (#86)."""
    occurrences = _process_inner_hits(hits, 0.0, query, assume_keyword_match=True)[0]
    holder = SearchResponse(
        query=query,
        results=[
            SearchHit(
                file_uuid=file_uuid,
                file_id=0,
                title="",
                speakers=[],
                tags=[],
                upload_time="",
                language="",
                occurrences=occurrences,
            )
        ],
        total_results=len(occurrences),
        total_files=1,
        page=1,
        page_size=len(occurrences),
        total_pages=1,
        search_time_ms=0.0,
    )
    _redact_snippets(holder, user_id, organization_id=organization_id, db=db)
    return holder.results[0].occurrences
