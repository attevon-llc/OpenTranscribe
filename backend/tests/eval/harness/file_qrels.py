"""File-level qrels and runs for the search-page surface (#1076 S1).

The Search page returns one row per FILE (``HybridSearchService.search`` collapses
chunks on ``file_uuid``), so the unit that is ranked and judged is the file, not the
chunk the chat benchmark scores. QMSum's gold spans already name their recording, so
the gold files are the distinct ``file_uuid`` of a query's spans.

Scoring reuses :func:`tests.eval.harness.metrics.evaluate` (``trec_eval -c`` zero
substitution, the harness tie-break re-sort); only the measure set and the document
ids differ from the chunk-level run. R@50 stands in for "is the right file anywhere in
the first page of 50", which is what a user paging the result list can reach.
"""

from __future__ import annotations

from collections.abc import Collection
from collections.abc import Iterable

from tests.eval.harness.metrics import RunDoc

#: Canonical name -> trec_eval measure. The search surface's reported set.
FILE_MEASURES: dict[str, str] = {
    "nDCG@10": "ndcg_cut.10",
    "R@50": "recall.50",
    "MRR": "recip_rank",
}


def gold_file_qrels(span_files: Iterable[str], indexed_files: Collection[str]) -> dict[str, int]:
    """Binary file judgements: every distinct gold file that has chunks in the index.

    A gold file with no indexed chunk cannot be retrieved by any system, so counting
    it would score every arm the same shortfall; it is dropped here, and a query left
    with no gold file is the caller's to count as unjudgeable.
    """
    return {file_uuid: 1 for file_uuid in sorted(set(span_files)) if file_uuid in indexed_files}


def file_run(ranked_files: Iterable[str]) -> list[RunDoc]:
    """A ranked file list as a run, keeping the Search page's order.

    Scores are strictly decreasing by position, so the evaluator's re-sort cannot
    reorder files; a file listed twice keeps its first (best) position.
    """
    ordered = list(dict.fromkeys(ranked_files))
    total = len(ordered)
    return [
        RunDoc(doc_id=file_uuid, score=float(total - position), file_uuid=file_uuid)
        for position, file_uuid in enumerate(ordered)
    ]
