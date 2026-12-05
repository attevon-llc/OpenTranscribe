"""Exact highlights for the displayed page of a fused hybrid search (#1076 SQ-H, arm H2).

RRF plus ``collapse`` returns inner hits without their highlights (documented in
``CLAUDE.md``), so a hybrid snippet used to be a regex-built approximation
(``highlighting._generate_synthetic_snippet``). This is the same cure the keyword path got in
#1064: highlight **only the page that is shown**, in ONE ``ids`` request that reuses the text leg
of the hybrid body, so the highlighter takes its terms from exactly the clause that matched.

Why not ``collapse.inner_hits`` with ``highlight`` on the hybrid body (arm H1)? OpenSearch runs
inner hits as one sub-search per collapsed group (the #1064 cost), and the over-fetch is 200
groups. The ids request touches at most ``page_size * SEARCH_MAX_SNIPPETS_PER_FILE`` documents.

Only occurrences that carry a keyword match are asked about: a semantic-only chunk does not
match the text leg, so it would come back with nothing anyway. A snippet is only replaced when
the highlighter returned a content highlight, so a failure or an empty answer leaves the
synthetic snippet in place. Everything here runs BEFORE ``snippet_redaction`` masks the page, so
the exact snippets are masked like every other.

Docs: https://docs.opensearch.org/latest/search-plugins/searching-data/highlight/ (the unified
highlighter, ``require_field_match``) and
https://docs.opensearch.org/latest/query-dsl/term/ids/.
"""

from __future__ import annotations

import logging
from typing import Any

from opensearchpy.exceptions import OpenSearchException

from app.services.search.highlighting import _extract_highlighted_field
from app.services.search.highlighting import _sanitize_html
from app.services.search.search_types import SearchHit
from app.services.search.space_routing import SpaceHandle

logger = logging.getLogger(__name__)


def hybrid_text_leg(search_body: dict[str, Any]) -> dict[str, Any] | None:
    """The text leg's ``bool`` of a fused hybrid body, or ``None`` for any other body."""
    queries = search_body.get("query", {}).get("hybrid", {}).get("queries")
    if not queries:
        return None
    leg: dict[str, Any] | None = queries[0].get("bool")
    return leg


def hydrate_hybrid_highlights(
    client: Any,
    page_hits: list[SearchHit],
    text_leg: dict[str, Any],
    highlight: dict[str, Any],
    query: str,
    space: SpaceHandle,
) -> None:
    """Replace the keyword snippets of ``page_hits`` with the highlighter's own, in place.

    The chunks are read through ``space``'s alias: the page came from there.

    Best-effort: an OpenSearch failure logs a warning and keeps the existing snippets.
    """
    wanted = {
        occ.chunk_id: occ
        for hit in page_hits
        for occ in hit.occurrences
        if occ.has_keyword_match and occ.chunk_id
    }
    if not wanted:
        return
    try:
        resp = client.search(
            index=space.read_alias,
            body={
                "size": len(wanted),
                "_source": False,
                "track_total_hits": False,
                "query": {
                    "bool": {
                        "must": text_leg["must"],
                        "filter": [*text_leg["filter"], {"ids": {"values": list(wanted)}}],
                    }
                },
                "highlight": highlight,
            },
        )
    except OpenSearchException as e:  # display-only enrichment, see module docstring
        logger.warning(f"Hybrid page highlight request failed for query='{query}': {e}")
        return
    for found in resp.get("hits", {}).get("hits", []):
        occ = wanted.get(found.get("_id", ""))
        marks = found.get("highlight") or {}
        fragments = marks.get("content") or marks.get("content.exact")
        if occ is None or not fragments:
            continue
        occ.snippet = _sanitize_html(" ... ".join(fragments))
        occ.match_type = "content"
        occ.speaker_highlighted = _extract_highlighted_field(marks, "speaker")
