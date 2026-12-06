"""Cross-encoder reranking for retrieved chunks, scored by the engine's ``Text.Rerank``.

Retrieval (BM25 + vector, RRF-fused) optimizes recall: it casts a wide net and
ranks by signals computed independently for query and document. A cross-encoder
scores the *pair* jointly, which is markedly better at judging whether a specific
transcript passage actually answers the question — the difference between "this
chunk mentions the budget" and "this chunk states the budget decision".

Since v0.8.0 (RF-R2) the model runs in the Rust engine (``ot-engine``), never in this
process: the pairs go to ``engine_client.text.rerank`` at the interactive admission class,
at most 64 passages per call (the engine's bound). Each passage, and the query, is cut to
2,000 code points here, because the engine answers a longer text with INVALID_ARGUMENT
instead of truncating; the cross-encoder reads 512 tokens, so the cut never removes text
the model would have seen.

When the engine is absent, unreachable, or does not serve the role or the model, the pool
keeps its retrieval order and a WARNING names why. The start-up probe
(``reranker_probe.py``) reports the same condition at ERROR once, before any chat meets it.
"""

from __future__ import annotations

import logging
from typing import Final

from app.core import chat_defaults
from app.engine_client import text as engine_text
from app.engine_client.errors import EngineError

logger = logging.getLogger(__name__)

#: Per-call deadline of a rerank. A chat turn is waiting; 64 short pairs score in well under a
#: second on the engine, so this bounds a stuck engine, not the work.
RERANK_TIMEOUT_S: Final = 30.0

#: The cross-encoder is ``ms-marco-MiniLM-L-6-v2`` — English MS MARCO. Reranking a
#: predominantly non-English pool with it does not merely fail to help: it REPLACES
#: the retrieval scores (``hit.score = float(score)``) with the output of a model
#: that cannot read the text, so a correct retrieval order is actively destroyed.
#: Retrieval order is the better answer there, so the pass is skipped.
#:
#: ⚠️ This is not the #363 question, which is whether the reranker helps on ENGLISH
#: (measured −20.6% QMSum / −32.7% synthetic nDCG@10 against retrieval's own top-12,
#: and deliberately NOT acted on pending the answer-quality axis in #463). This skip
#: is narrower and needs no such measurement: an English model scoring Spanish is
#: unfit by construction, not by margin.
_MAX_NON_ENGLISH_SHARE = 0.5


def _is_mostly_non_english(hits: list) -> bool:
    """Whether the pool is predominantly in a language the cross-encoder cannot read.

    Only hits with a KNOWN language vote. A chunk whose file predates language
    detection is neither evidence for English nor against it — the same
    three-bucket rule ``chat/language.py`` applies — so counting unknowns either way
    would make the decision turn on library age rather than on language.

    Args:
        hits: The candidate pool, in retrieval order.

    Returns:
        True when more than half the voting hits are non-English.
    """
    from app.services.chat.language import normalize_language

    codes = [normalize_language(getattr(hit, "language", "")) for hit in hits]
    voting = [code for code in codes if code is not None]
    if not voting:
        return False
    non_english = sum(1 for code in voting if code != "en")
    return non_english > len(voting) * _MAX_NON_ENGLISH_SHARE


def rerank(
    query: str,
    hits: list,
    *,
    max_pairs: int = 50,
    multilingual_enabled: bool = False,
) -> list:
    """Reorder ``hits`` by cross-encoder relevance to ``query``.

    Args:
        query: The (possibly rewritten) question.
        hits: Chunk hits from retrieval, in retrieval order.
        max_pairs: Ceiling on pairs scored — scoring is linear in pair count and
            this runs inside a request, so the tail of a large candidate pool is
            left in retrieval order rather than blowing the latency budget.
        multilingual_enabled: Opt-in switch for the #453/ML1 multilingual arm
            (``chat.rag.multilingual_rerank_enabled``, default ``False``
            everywhere nothing has wired the setting through yet). When
            ``False`` — the shipped behaviour — a predominantly non-English
            pool is left in retrieval order, exactly as before this parameter
            existed. When ``True``, that pool is scored with
            :data:`C.CHAT_RERANKER_MODEL_MULTILINGUAL` instead of being
            skipped; an English-majority pool is unaffected either way.

    Returns:
        Hits reordered best-first, each carrying its engine logit as ``score``. Returns the
        input unchanged (the "no rerank" degrade, logged at WARNING) when the engine is
        absent, does not serve the role or the model, or the call fails — degraded ranking
        beats a failed answer.
    """
    if not hits or len(hits) == 1:
        return hits

    head = hits[:max_pairs]
    tail = hits[max_pairs:]

    # Checked against the HEAD, not the whole pool: the head is what would actually
    # be rescored, and the tail keeps its retrieval scores either way.
    non_english_head = _is_mostly_non_english(head)
    if non_english_head and not multilingual_enabled:
        logger.info(
            "Skipping chat reranking: the candidate pool is predominantly non-English "
            "and %s is an English MS MARCO model. Keeping retrieval order.",
            chat_defaults.CHAT_RERANKER_MODEL,
        )
        return hits

    model_id = (
        chat_defaults.CHAT_RERANKER_MODEL_MULTILINGUAL
        if non_english_head
        else chat_defaults.CHAT_RERANKER_MODEL
    )
    try:
        result = engine_text.rerank(
            model_id,
            _cut(query),
            [_cut(hit.content) for hit in head],
            priority=engine_text.INTERACTIVE,
            timeout_s=RERANK_TIMEOUT_S,
        )
    except engine_text.TextUnavailableError as exc:
        logger.warning("Chat reranking skipped, keeping retrieval order: %s", exc)
        return hits
    except EngineError:
        logger.warning(
            "Chat reranking failed on the engine, keeping retrieval order", exc_info=True
        )
        return hits

    scored = sorted(zip(head, result.logits, strict=True), key=lambda pair: pair[1], reverse=True)
    reordered = []
    for hit, score in scored:
        hit.score = score
        reordered.append(hit)
    return reordered + tail


def _cut(text: str) -> str:
    """At most ``MAX_CODE_POINTS`` code points (a ``str`` slice counts code points)."""
    return text[: engine_text.MAX_CODE_POINTS]
