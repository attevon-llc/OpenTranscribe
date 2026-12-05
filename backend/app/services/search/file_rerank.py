"""File-level scoring arms of the Search page (#1076 SQ-R, plan section 8.2 arms 1 and 3).

Collapse keeps one hit per file with the score of its best chunk. Two knobs (env-only, #566,
both default off) add to that score in the app, over the fused window that is already in memory:

* ``SEARCH_FILE_SCORE_BETA``: ``beta * ln(1 + matching chunks)``, so a file that matches in many
  places outranks one lucky chunk.
* ``SEARCH_SUMMARY_RRF_WEIGHT``: ``weight / (k + rank)`` where ``rank`` is the file's place in the
  summary plane's own ranked list and ``k`` is ``SEARCH_RRF_RANK_CONSTANT``, i.e. the summary plane
  as a third RRF list at file level only. It reorders files the chunk plane already returned; a
  file only the summary plane matched is not added (that would be a recall arm, measured apart).

Only a fused (RRF) response is adjusted: the terms are in RRF units, and a BM25-only response
carries raw BM25 scores on another scale. The summary plane is read through
``HybridSearchService.search_summary_plane``, which resolves the caller's tenant space itself.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING
from typing import Any

from app.core.config import settings
from app.services.search.result_processing import _normalize_relevance_percent
from app.services.search.search_types import SearchHit

if TYPE_CHECKING:
    from app.services.search.hybrid_search_service import HybridSearchService

#: How many files of the summary plane's ranking are read. At k = 30 a file at rank 100 adds
#: under a quarter of what rank 1 adds, so the tail of a deeper list is not worth a bigger read.
SUMMARY_RANK_DEPTH = 100

#: Reorders the fused file hits of one search in place.
FileRerank = Callable[[list[SearchHit]], None]


@dataclass(frozen=True)
class FileScoreArms:
    """The configured file-level terms; at least one is on."""

    chunk_count_beta: float
    summary_weight: float
    rank_constant: int


def file_score_arms() -> FileScoreArms | None:
    """The configured arms, or ``None`` when both are off (the default)."""
    beta = settings.SEARCH_FILE_SCORE_BETA
    weight = settings.SEARCH_SUMMARY_RRF_WEIGHT
    if beta <= 0 and weight <= 0:
        return None
    return FileScoreArms(
        chunk_count_beta=beta,
        summary_weight=weight,
        rank_constant=settings.SEARCH_RRF_RANK_CONSTANT,
    )


def apply_file_score(
    grouped: list[SearchHit], arms: FileScoreArms, summary_ranks: dict[str, int]
) -> None:
    """Add the arms' terms to each file's score, in place, and refresh the displayed percent.

    ``summary_ranks`` maps a file to its 1-based place in the summary plane's ranking.
    """
    for hit in grouped:
        hit.relevance_score += arms.chunk_count_beta * math.log1p(hit.total_occurrences)
        rank = summary_ranks.get(hit.file_uuid)
        if rank is not None:
            hit.relevance_score += arms.summary_weight / (arms.rank_constant + rank)
    _normalize_relevance_percent(grouped)


def build_file_rerank(
    service: HybridSearchService,
    query: str,
    user_id: int,
    *,
    organization_id: int | None,
    **filters: Any,
) -> FileRerank | None:
    """The reranker for one search, or ``None`` when no file-level arm is on.

    Args:
        service: Reads the summary plane.
        query: The cleaned query the chunk plane was asked.
        user_id: The caller.
        organization_id: The caller's tenant; the summary read routes by it.
        **filters: The search's own filters, passed unchanged to ``search_summary_plane`` so the
            summary list covers exactly the files the chunk list may show.
    """
    arms = file_score_arms()
    if arms is None or not query:
        return None

    def rerank(grouped: list[SearchHit]) -> None:
        ranks: dict[str, int] = {}
        if arms.summary_weight > 0:
            hits, _total = service.search_summary_plane(
                query,
                user_id,
                organization_id=organization_id,
                page=1,
                page_size=SUMMARY_RANK_DEPTH,
                **filters,
            )
            ranks = {h["file_uuid"]: i for i, h in enumerate(hits, 1) if h.get("file_uuid")}
        apply_file_score(grouped, arms, ranks)

    return rerank
