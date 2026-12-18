"""Mark the sentence of a semantic hit that is closest to the query (#1076 SQ-H, plan 7.2).

A semantic-only occurrence has no keyword to highlight. For each such occurrence on the
displayed page this picks the sentence of its snippet whose embedding is closest to the query's
and wraps it in ``<mark class="semantic">``:

* sentences come from the shared ``sentence_splitter`` and are embedded through the provider of
  the caller's tenant space (``SpaceHandle.provider.embed_documents``), one batch per page, at most ``MAX_SENTENCES`` sentences;
* similarity is cosine computed here, in app memory. No score is read from OpenSearch, so the
  ``cosinesimil`` conversion trap (``(1 + cosine) / 2``) does not apply, and no similarity number
  is ever shown;
* the pick runs on the unmasked snippet, inside the deployment: embedding sees unredacted text,
  which is why the provider egress guard (``embeddings/egress.py``) governs it like indexing;
* the mark is applied BEFORE ``snippet_redaction.mask_snippets`` and survives it: masking splits
  ``<mark>`` tags out, masks the text runs and restores the tags, so a sentence the viewer's policy
  masks is masked inside its mark. A fail-closed page has no snippet text, hence no marks.

It is a progressive enhancement with a hard time budget: when the provider is slower than
``SEARCH_SEMANTIC_HIGHLIGHT_BUDGET_MS`` or fails, the page keeps its existing word marks, the skip
is logged and counted (``search_semantic_highlight_skipped_total``), and nothing is raised.

OpenSearch's ``type: semantic`` highlighter is not used: it needs an ML Commons-deployed
TorchScript highlighter model, which #978 removes and managed domains cannot host.
"""

from __future__ import annotations

import html
import logging
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import dataclass

import numpy as np

from app.core.constants.search import SEARCH_SEMANTIC_HIGHLIGHT_BUDGET_MS
from app.core.constants.search import SEARCH_SEMANTIC_HIGHLIGHT_MAX_SENTENCES
from app.services.embeddings import telemetry
from app.services.embeddings.types import EmbeddingProviderError
from app.services.search.search_types import SearchHit
from app.services.search.search_types import SearchOccurrence
from app.services.search.semantic_clause import query_vector
from app.services.search.sentence_splitter import split_into_sentences
from app.services.search.space_routing import SpaceHandle

logger = logging.getLogger(__name__)

MAX_SENTENCES = SEARCH_SEMANTIC_HIGHLIGHT_MAX_SENTENCES
MARK_OPEN = '<mark class="semantic">'
MARK_CLOSE = "</mark>"

# The embedding call runs here so the request can stop waiting at the budget; a call that
# outlives it ends on the provider's own timeout. A module-level pool also keeps the futures
# referenced (CPython drops an unreferenced running task's result, not the thread).
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="semantic-highlight")


@dataclass
class _Candidate:
    occurrence: SearchOccurrence
    spans: list[tuple[int, int]]
    texts: list[str]


def _candidates(hits: list[SearchHit]) -> list[_Candidate]:
    """Semantic occurrences with 2+ sentences, in page order, within the sentence cap."""
    found: list[_Candidate] = []
    budget = MAX_SENTENCES
    for hit in hits:
        for occ in hit.occurrences:
            if occ.has_keyword_match or not occ.snippet:
                continue
            spans: list[tuple[int, int]] = []
            cursor = 0
            for sentence in split_into_sentences(occ.snippet, hit.language or None):
                start = occ.snippet.find(sentence, cursor)
                if start < 0:
                    continue
                spans.append((start, start + len(sentence)))
                cursor = start + len(sentence)
            if len(spans) < 2:
                continue
            if len(spans) > budget:
                return found
            budget -= len(spans)
            texts = [html.unescape(occ.snippet[s:e]) for s, e in spans]
            found.append(_Candidate(occ, spans, texts))
    return found


def _embed(
    query: str, texts: list[str], space: SpaceHandle
) -> tuple[list[float], list[list[float]]] | None:
    """Query vector (cached) and sentence vectors of ``space``'s model, else ``None``.

    ``None`` when the space has no usable provider (failed served-model check, no provider) or
    the query vector could not be made: sentences are never embedded with another space's model.
    """
    vector = query_vector(query, space)
    if vector is None or space.provider is None:
        return None
    return vector, space.provider.embed_documents(texts)


def _best_indexes(
    query_vec: list[float], sentence_vecs: list[list[float]], candidates: list[_Candidate]
) -> list[int]:
    """For each candidate, the index of its sentence with the highest cosine to the query."""
    matrix = np.asarray(sentence_vecs, dtype=np.float64)
    query = np.asarray(query_vec, dtype=np.float64)
    norms = np.linalg.norm(matrix, axis=1) * np.linalg.norm(query)
    cosine = (matrix @ query) / np.where(norms == 0.0, 1.0, norms)
    best: list[int] = []
    offset = 0
    for cand in candidates:
        width = len(cand.texts)
        best.append(int(np.argmax(cosine[offset : offset + width])))
        offset += width
    return best


def mark_semantic_sentences(
    hits: list[SearchHit],
    query: str,
    space: SpaceHandle,
    *,
    budget_ms: float = SEARCH_SEMANTIC_HIGHLIGHT_BUDGET_MS,
) -> set[int]:
    """Mark the best sentence of each semantic occurrence on the page, in place.

    Returns:
        ``id()`` of the occurrences that got a mark; the caller skips word marks on those.
    """
    if not space.semantic_available:
        return set()
    candidates = _candidates(hits)
    if not candidates:
        return set()
    texts = [text for cand in candidates for text in cand.texts]
    future = _executor.submit(_embed, query, texts, space)
    try:
        embedded = future.result(timeout=budget_ms / 1000)
    except FutureTimeoutError:
        logger.info("Semantic highlight skipped: provider over the %s ms budget", budget_ms)
        telemetry.count_semantic_highlight_skipped("timeout")
        return set()
    except EmbeddingProviderError as exc:
        logger.warning("Semantic highlight skipped: embedding failed (%s)", exc.reason)
        telemetry.count_semantic_highlight_skipped(exc.reason)
        return set()
    if embedded is None:
        return set()

    marked: set[int] = set()
    for cand, index in zip(candidates, _best_indexes(*embedded, candidates), strict=True):
        start, end = cand.spans[index]
        snippet = cand.occurrence.snippet
        cand.occurrence.snippet = (
            f"{snippet[:start]}{MARK_OPEN}{snippet[start:end]}{MARK_CLOSE}{snippet[end:]}"
        )
        marked.add(id(cand.occurrence))
    return marked
