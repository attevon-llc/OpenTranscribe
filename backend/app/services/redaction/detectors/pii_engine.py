"""PII detector: Presidio-compatible analysis in the engine (``Text.DetectPii``).

The engine runs the analyzer v0.7.0 built here (Presidio 2.2.366's recognizers, the app's own
``US_SSN`` pattern recognizer, ``en_core_web_sm`` for names and places, and GLiNER when
``pii_use_gliner`` is on), ported to Rust and measured span-for-span against it (RF-P1/RF-P2,
RF-T2). It returns Presidio's raw rows; the app's part stays here and is unchanged: the 2,000
character chunks, the ``_ENTITY_MAP`` relabelling and the ``pii_entities`` / ``pii_confidence``
filters (``_spans_from_raw``).

**Three outcomes, as before** (``detectors.DetectorUnavailableError``):

* found nothing: ``[]``;
* could not run at all (no engine, the ``text.pii`` role or the GLiNER model not served):
  :class:`DetectorUnavailableError`. GLiNER on and not served is NOT answered with
  patterns-only spans: that would read as a scan with the name model when it had none;
* a call that was sent and failed: the ``EngineError`` propagates, and the segment's result
  is a failure (worth re-running), never a partial list.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

from app.core import redaction_defaults
from app.core.config import settings
from app.engine_client import text as text_client
from app.services.redaction.detectors import DetectorUnavailableError
from app.services.redaction.detectors import engine_timeout_s
from app.services.redaction.spans import RedactionSpan
from app.services.redaction.spans import build_word_offsets
from app.services.redaction.spans import map_char_span_to_words
from app.utils.exception_log_safety import MessageFreeTracebackFilter

logger = logging.getLogger(__name__)
# Detector and masking errors can quote the transcript text they were handed (issue #1022).
logger.addFilter(MessageFreeTracebackFilter())

# Presidio entity type → our entity_type label.
_ENTITY_MAP = {
    "PERSON": "NAME",
    "EMAIL_ADDRESS": "EMAIL",
    "PHONE_NUMBER": "PHONE",
    "US_SSN": "SSN",
    "CREDIT_CARD": "CREDIT_CARD",
    "IBAN_CODE": "IBAN",
    "IP_ADDRESS": "IP_ADDRESS",
    "US_BANK_NUMBER": "BANK_ACCOUNT",
    "LOCATION": "LOCATION",
    "GPE": "LOCATION",
    "ADDRESS": "ADDRESS",
    "ORGANIZATION": "ORGANIZATION",
    "ORG": "ORGANIZATION",
    "NRP": "NAME",
}

# Chars per analysed piece: each chunk is analysed as its own document, as v0.7.0 did. Equal to
# the contract's per-text bound, so one chunk is one text of the call.
_MAX_CHARS = text_client.MAX_CODE_POINTS


def _ner_model(cfg: dict) -> str | None:
    """The span model ``pii_use_gliner`` asks for, or ``None`` for spaCy names only."""
    use_gliner = bool(cfg.get("pii_use_gliner", settings.REDACTION_PII_USE_GLINER))
    return redaction_defaults.REDACTION_PII_GLINER_MODEL if use_gliner else None


def _analyze(chunks: list[str], cfg: dict, priority: text_client.Priority) -> text_client.PiiResult:
    """One engine analysis of ``chunks``; unavailability becomes the detector's own error."""
    try:
        return text_client.detect_pii(
            chunks,
            ner_model_id=_ner_model(cfg),
            priority=priority,
            timeout_s=engine_timeout_s(priority),
        )
    except text_client.TextUnavailableError as exc:
        raise DetectorUnavailableError(
            f"the engine cannot run PII analysis here ({exc}); this text was never examined for PII"
        ) from exc


def probe(cfg: dict) -> None:
    """Raise :class:`DetectorUnavailableError` unless the engine can run PII analysis now.

    Args:
        cfg: Detection config; ``pii_use_gliner`` decides whether the span model is required.
    """
    try:
        text_client.require(text_client.FEATURE_PII, _ner_model(cfg))
    except text_client.TextUnavailableError as exc:
        raise DetectorUnavailableError(f"the engine cannot run PII analysis here ({exc})") from exc


def _chunks(text: str) -> list[tuple[int, str]]:
    return [(base, text[base : base + _MAX_CHARS]) for base in range(0, len(text), _MAX_CHARS)]


def _filters(cfg: dict) -> tuple[set, float]:
    keep_entities = set(cfg.get("pii_entities", redaction_defaults.REDACTION_PII_ENTITIES))
    min_score = float(
        cfg.get("pii_confidence", redaction_defaults.DEFAULT_REDACTION_PII_CONFIDENCE)
    )
    return keep_entities, min_score


def detect_pii(
    text: str,
    words: list[dict] | None,
    cfg: dict,
    *,
    priority: text_client.Priority = text_client.INTERACTIVE,
) -> list[RedactionSpan]:
    """Return PII spans (category='pii') for one segment's text.

    Args:
        text: The segment text to examine.
        words: Word timings, used to map char spans back to word indices.
        cfg: Detection config (``pii_entities``, ``pii_confidence``, ``pii_use_gliner``).
        priority: The engine admission class; a person is waiting unless the caller says not.

    Returns:
        The PII spans found. An empty list means the analyzer ran and found
        nothing — never that it could not run.

    Raises:
        DetectorUnavailableError: The engine cannot run the analysis, so nothing was examined.
        EngineError: A call that was sent failed. Every chunk is in the one call, so a
            failure never leaves earlier chunks' spans standing as the segment's result.
    """
    if not text or not text.strip():
        return []
    return detect_pii_batch([(text, words)], cfg, priority=priority)[0]


def detect_pii_batch(
    items: Sequence[tuple[str, list[dict] | None]],
    cfg: dict,
    *,
    priority: text_client.Priority = text_client.BULK,
) -> list[list[RedactionSpan]]:
    """Analyse many segments in as few engine calls as the contract allows.

    Each 2,000-character chunk is its own text of the call, so each is analysed as its own
    document exactly as before; batching texts into one call does not merge documents (the
    spaCy once-per-document ``PERSON`` property that forbids batching snippets into one
    ``analyze()`` is a property of one text, not of one call).

    Returns:
        One span list per item, in order (empty for blank text).

    Raises:
        DetectorUnavailableError: The engine cannot run the analysis.
        EngineError: A call that was sent failed; nothing partial is returned.
    """
    chunks: list[str] = []
    origin: list[tuple[int, int]] = []  # (item index, char offset)
    for idx, (text, _words) in enumerate(items):
        if not text or not text.strip():
            continue
        for base, chunk in _chunks(text):
            chunks.append(chunk)
            origin.append((idx, base))
    out: list[list[RedactionSpan]] = [[] for _ in items]
    if not chunks:
        return out

    result = _analyze(chunks, cfg, priority)
    keep_entities, min_score = _filters(cfg)
    offsets_by_item = {
        idx: build_word_offsets(items[idx][0], items[idx][1]) for idx, _ in set(origin)
    }
    for (idx, base), rows in zip(origin, result.items, strict=True):
        raw = [(r.entity, r.start, r.end, r.score) for r in rows]
        out[idx].extend(
            _spans_from_raw(
                raw, base, offsets_by_item[idx], keep_entities, min_score, result.revision
            )
        )
    return out


def _spans_from_raw(
    raw: list[tuple],
    base: int,
    word_offsets: list[tuple[int, int]],
    keep_entities: set,
    min_score: float,
    revision: str | None = None,
) -> list[RedactionSpan]:
    """Turn one chunk's analyzer output into spans, offset back to absolute positions.

    ``raw`` items are ``(entity_type, start, end, score)`` as the analyzer returned them.
    ``revision`` is the analyzer's (the engine's ``pii_revision``), stored with each span.
    """
    spans: list[RedactionSpan] = []
    for entity_raw, r_start, r_end, score in raw:
        entity_type = _ENTITY_MAP.get(entity_raw)
        if entity_type is None or entity_type not in keep_entities:
            continue
        if score < min_score:
            continue
        cs, ce = base + r_start, base + r_end
        ws, we = map_char_span_to_words(word_offsets, cs, ce)
        spans.append(
            RedactionSpan(
                char_start=cs,
                char_end=ce,
                word_start=ws,
                word_end=we,
                category="pii",
                entity_type=entity_type,
                detector="presidio",
                confidence=float(score),
                revision=revision or None,
            )
        )
    return spans
