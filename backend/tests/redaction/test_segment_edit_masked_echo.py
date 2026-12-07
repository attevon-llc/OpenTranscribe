"""A segment edit must never write the masked rendering over the stored original (E-1).

The transcript read returns masked text (``[NAME]``, blur markup, asterisks, or the
masking-unavailable placeholder). The editor opens on that text and PUTs it back, so a typo
fix would replace the original with its mask for good. The server refuses such a write.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.core import redaction_defaults
from app.core.redaction_config import EffectiveRedactionConfig
from tests.redaction.segment_put_harness import put_segment_text

ORIGINAL = "Talia Yarrow agreed to call back"
SPAN = {
    "char_start": 0,
    "char_end": 12,
    "word_start": 0,
    "word_end": 1,
    "category": "pii",
    "entity_type": "NAME",
    "detector": "presidio",
    "confidence": 0.9,
}


def _cfg(style: str = "label", *, enabled: bool = True) -> EffectiveRedactionConfig:
    return EffectiveRedactionConfig(
        enabled=enabled,
        enabled_categories={"pii"},
        pii_entities=set(redaction_defaults.REDACTION_PII_ENTITIES),
        style=style,
    )


def _put(monkeypatch: pytest.MonkeyPatch, new_text: str, cfg: EffectiveRedactionConfig):
    return put_segment_text(monkeypatch, new_text, cfg, stored_text=ORIGINAL, redactions=[SPAN])


@pytest.mark.parametrize(
    ("style", "edited"),
    [
        ("label", "[NAME] agreed to call back soon"),
        ("asterisks", "************ agreed to call back soon"),
        ("first_letter", "T*********** agreed to call back soon"),
        (
            "blur",
            '<span class="redacted" data-cat="pii">Talia Yarrow</span> agreed to call back soon',
        ),
    ],
)
def test_a_put_carrying_the_mask_is_refused_and_the_original_survives(monkeypatch, style, edited):
    seg = SimpleNamespace(text=ORIGINAL)
    with pytest.raises(HTTPException) as refused:
        seg = _put(monkeypatch, edited, _cfg(style))

    assert refused.value.status_code == 422
    assert seg.text == ORIGINAL


def test_the_masking_unavailable_placeholder_is_refused(monkeypatch):
    with pytest.raises(HTTPException) as refused:
        _put(monkeypatch, redaction_defaults.REDACTION_LLM_FAILSAFE_TEXT, _cfg())

    assert refused.value.status_code == 422


def test_an_edit_without_the_mask_is_written(monkeypatch):
    seg = _put(monkeypatch, "Talia Yarrow agreed to call back soon", _cfg())

    assert seg.text == "Talia Yarrow agreed to call back soon"


def test_an_edit_that_keeps_a_token_the_original_already_had_is_written(monkeypatch):
    seg = _put(monkeypatch, "Talia Yarrow wrote [NAME] a note", _cfg(enabled=False))

    assert seg.text == "Talia Yarrow wrote [NAME] a note"
