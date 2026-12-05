"""The files total of a result list: the same on every page, and honest about its cap.

#1076 SQ-P, plan section 9.1. ``total_files`` used to be the length of the in-memory window
the page was cut from, and that window grows with the page number (the keyword over-fetch and
the hybrid BM25 backfill both scale with it), so the total said 200 on page 1 and grew while
paging. Now it comes from counts that do not depend on the page:

* **keyword (BM25) lists**: the ``total_files`` cardinality the BM25 collapse body already
  carries (a ``size: 0``-style aggregation over the whole match set, not the fetched groups);
* **hybrid lists**: that same BM25 count, plus the fused window's files the BM25 query does not
  match. The window is sized as for page 1 on every page (#1079), so it is page-independent
  too; the extra ``window_files`` aggregation rides on the backfill's BM25 request, so the total
  costs no extra round trip. kNN has no total, so semantic matches outside the window are not
  counted: the hybrid total is an estimate and the page says "about N files".

``cardinality`` is HyperLogLog++: exact up to ``precision_threshold`` (10,000 distinct files),
approximate above it (https://docs.opensearch.org/latest/aggregations/metric/cardinality/).

The pages walk at most ``SEARCH_MAX_OVERFETCH`` files. A longer list reports
``results_capped`` and ``reachable_files``, and the UI states the cap (Q12: no silent cap).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from app.core.config import settings
from app.services.search.search_types import SearchResponse

#: Exact distinct-file counts up to this many files.
FILES_PRECISION = 10000
#: The aggregation name ``_build_collapsed_bm25_body`` gives its distinct-file count.
TOTAL_FILES_AGG = "total_files"
#: The backfill's count of fused-window files that the BM25 query matches.
WINDOW_FILES_AGG = "window_files"


def files_cardinality() -> dict[str, Any]:
    """A distinct-file count, exact up to :data:`FILES_PRECISION` files."""
    return {"cardinality": {"field": "file_uuid", "precision_threshold": FILES_PRECISION}}


def window_files_agg(window_uuids: Sequence[str]) -> dict[str, Any]:
    """How many of the fused window's files the request's (BM25) query matches."""
    return {
        "filter": {"terms": {"file_uuid": list(window_uuids)}},
        "aggs": {"files": files_cardinality()},
    }


def bm25_files_total(response: dict[str, Any]) -> int | None:
    """The BM25 body's distinct-file count, or ``None`` when the response carries none."""
    value = (response.get("aggregations") or {}).get(TOTAL_FILES_AGG, {}).get("value")
    return None if value is None else int(value)


def fused_files_total(bm25_response: dict[str, Any], window_size: int) -> int | None:
    """BM25 files plus the window's files the BM25 query does not match; ``None`` if unknown."""
    bm25 = bm25_files_total(bm25_response)
    in_window = (
        (bm25_response.get("aggregations") or {})
        .get(WINDOW_FILES_AGG, {})
        .get("files", {})
        .get("value")
    )
    if bm25 is None or in_window is None:
        return None
    return bm25 + window_size - min(int(in_window), window_size)


def apply_files_total(
    result: SearchResponse, total_files: int, *, estimated: bool, page_size: int
) -> None:
    """Set the total, the page count over the reachable part, and the cap flags on ``result``."""
    cap = settings.SEARCH_MAX_OVERFETCH
    reachable = min(total_files, cap)
    result.total_files = total_files
    result.total_files_estimated = estimated or total_files > FILES_PRECISION
    result.reachable_files = reachable
    result.results_capped = total_files > cap
    result.total_pages = max(1, -(-reachable // page_size))
