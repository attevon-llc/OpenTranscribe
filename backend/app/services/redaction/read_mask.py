"""The read-time mask: one segment's text masked from its cached spans and the user's config.

Pure functions of (text, cached spans, config), no database: detection
(``service.RedactionService``) caches the spans once per transcript, and every display,
export and LLM path masks through :func:`mask_segment` at read time.
"""

from __future__ import annotations

from app.core.redaction_config import EffectiveRedactionConfig
from app.services.redaction.detectors import wordlist
from app.services.redaction.spans import apply_redactions


def mask_segment(
    text: str,
    cached_spans: list[dict] | None,
    words: list[dict] | None,
    cfg: EffectiveRedactionConfig,
    reveal_categories: set[str] | None = None,
) -> tuple[str, list[dict]]:
    """Apply masking to one segment's text. Returns (masked_text, applied_span_dicts)."""
    if not cfg.enabled or not text:
        return text, []

    allowset = {a.strip().lower() for a in cfg.allowlist if a.strip()}
    spans: list = []

    for raw in cached_spans or []:
        cat = raw.get("category")
        # Filter cached PII by the entity types the user/admin actually wants masked.
        if cat == "pii" and raw.get("entity_type") not in cfg.pii_entities:
            continue
        # Allowlist (read-time) — never mask explicitly allowed words.
        covered = text[raw.get("char_start", 0) : raw.get("char_end", 0)].strip().lower()
        if covered and covered in allowset:
            continue
        spans.append(raw)

    # Custom words are per-user → matched at read time.
    if "custom" in cfg.enabled_categories and cfg.custom_words:
        spans.extend(
            s.model_dump()
            for s in wordlist.find_custom_spans(text, cfg.custom_words, words, cfg.allowlist)
        )

    masked, applied = apply_redactions(
        text,
        spans,
        style=cfg.style,
        enabled_categories=cfg.enabled_categories,
        reveal_categories=reveal_categories or set(),
    )
    return masked, [s.model_dump() for s in applied]


def is_segment_toxic(toxicity: dict | None, cfg: EffectiveRedactionConfig) -> bool:
    """Whether a segment should be flagged toxic given the user's threshold."""
    if not toxicity or "toxicity" not in cfg.enabled_categories:
        return False
    return float(toxicity.get("toxic", 0.0)) >= cfg.toxicity_threshold
