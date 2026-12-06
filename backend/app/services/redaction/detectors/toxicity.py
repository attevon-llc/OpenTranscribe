"""Toxicity detector — segment-level scoring (no word spans), in the engine (``Text.Classify``).

Default: ``unitary/toxic-bert`` (English, multi-label). For non-English segments the
multilingual toxic XLM-RoBERTa model is used. Produces a score dict per segment stored on
``transcript_segment.toxicity``; the read-time layer flags/blurs a segment when ``toxic``
exceeds the user's threshold. The engine applies the model's own activation (sigmoid for
these multi-label heads) and truncates as the transformers pipeline did (512 tokens); this
module sends the first 2,000 characters of a segment, as before, and shapes the reply.

**A model the engine does not serve raises :class:`DetectorUnavailableError`; a call
that failed propagates.** Neither degrades to ``None``. ``None`` is the legitimate
answer for *blank text*, and it used to also be the answer for "the weights are not on
this box" and for "the pipeline blew up" — three states, one value, and
``detect_segment_spans`` logged the difference at ``logger.debug`` and dropped it. A
toxicity-only fault was therefore completely invisible: nothing marked the file, nothing
reported a skip, and the cached ``toxicity`` column read as "scored, not toxic".

The two dispositions differ downstream exactly as they do for PII: unavailability is a
reported skip (re-running serves no model) and a failed call is a hard failure worth
re-running. What they deliberately do NOT do is withhold text — see
``config._DETECTOR_CATEGORIES``, where ``toxicity`` maps to no category, because this
detector emits no spans and so can leave nothing unmasked.
"""

from __future__ import annotations

import logging

from app.core import redaction_defaults
from app.engine_client import text as text_client
from app.services.redaction.detectors import DetectorUnavailableError
from app.services.redaction.detectors import engine_timeout_s
from app.utils.exception_log_safety import MessageFreeTracebackFilter

logger = logging.getLogger(__name__)
# Detector and masking errors can quote the transcript text they were handed (issue #1022).
logger.addFilter(MessageFreeTracebackFilter())

# Characters of a segment that are scored (the model reads at most 512 tokens of them).
_MAX_CHARS = text_client.MAX_CODE_POINTS


def _model_for_language(language: str | None) -> str:
    if language and language.lower() not in ("en", "en-us", "english", "auto", ""):
        return redaction_defaults.REDACTION_TOXICITY_MODEL_MULTI
    return redaction_defaults.REDACTION_TOXICITY_MODEL_EN


def probe(language: str | None = None) -> None:
    """Raise :class:`DetectorUnavailableError` unless the engine serves this language's model."""
    model_name = _model_for_language(language)
    try:
        text_client.require(text_client.FEATURE_CLASSIFY, model_name)
    except text_client.TextUnavailableError as exc:
        raise DetectorUnavailableError(
            f"the engine cannot score toxicity with {model_name} here ({exc})"
        ) from exc


def _normalize_scores(scores: dict[str, float], model_name: str) -> dict[str, float | str]:
    """Every label's score (lower-cased) plus a ``toxic`` summary and the model name."""
    out = {str(label).lower(): float(score) for label, score in scores.items()}
    # Derive a single "toxic" probability across common label schemes.
    toxic = out.get("toxic") or out.get("toxicity") or out.get("label_1") or out.get("hate") or 0.0
    out["toxic"] = float(toxic)
    return {**out, "model": model_name}


def score_text(
    text: str,
    language: str | None = None,
    *,
    priority: text_client.Priority = text_client.INTERACTIVE,
) -> dict | None:
    """Return a toxicity score dict for one segment.

    Args:
        text: The segment text to score.
        language: Transcript language, selecting the English or multilingual model.
        priority: The engine admission class; a person is waiting unless the caller says not.

    Returns:
        The score dict, or ``None`` for blank text — the one meaning of ``None``.

    Raises:
        DetectorUnavailableError: The engine does not serve the model, so nothing was scored.
        EngineError: The call failed. It ran and failed, which is worth re-running;
            unavailability is not.
    """
    if not text or not text.strip():
        return None
    return score_texts([text], language, priority=priority)[0]


def score_texts(
    texts: list[str],
    language: str | None = None,
    *,
    priority: text_client.Priority = text_client.BULK,
) -> list[dict | None]:
    """Score many segments in as few engine calls as the contract allows.

    Args:
        texts: Segment texts, in order.
        language: Transcript language, selecting the English or multilingual model.
        priority: The engine admission class; a worker's scan unless the caller says not.

    Returns:
        A list aligned 1:1 with ``texts``, ``None`` for blanks.

    Raises:
        DetectorUnavailableError: The engine does not serve the model. It used to return
            ``[None] * len(texts)`` — the same value a transcript of blank segments
            produces — so ``detect_and_store`` wrote a full column of NULL toxicity
            scores and reported the detector as having run.
        EngineError: A call failed; nothing partial is returned.
    """
    model_name = _model_for_language(language)
    idx_map = [i for i, t in enumerate(texts) if t and t.strip()]
    results: list[dict | None] = [None] * len(texts)
    if not idx_map:
        return results
    try:
        reply = text_client.classify(
            model_name,
            [texts[i][:_MAX_CHARS] for i in idx_map],
            priority=priority,
            timeout_s=engine_timeout_s(priority),
        )
    except text_client.TextUnavailableError as exc:
        raise DetectorUnavailableError(
            f"the engine cannot score toxicity with {model_name} here ({exc}); these "
            "segments were never scored for toxicity"
        ) from exc
    for slot, scores in zip(idx_map, reply.items, strict=True):
        results[slot] = _normalize_scores(scores, model_name)
    return results
