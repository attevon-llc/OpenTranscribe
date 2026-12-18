"""The read-time mask: ``mask_segment`` and ``is_segment_toxic`` pinned on literal inputs.

Both are pure functions of (text, cached spans, config). Every display, export and LLM path
masks through them, yet no unit test called them directly: the chat suites stub
``mask_segment`` and the pipeline test needs a database. Each case below fails if one filter
(master switch, PII entity list, allowlist, custom words, reveal, toxicity threshold) is
removed or inverted.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from app.core.redaction_config import EffectiveRedactionConfig
from app.services.redaction.service import RedactionService

TEXT = "call Bob at 555-1234 now darn"
PHONE = {"category": "pii", "entity_type": "PHONE_NUMBER", "char_start": 12, "char_end": 20}
PERSON = {"category": "pii", "entity_type": "PERSON", "char_start": 5, "char_end": 8}


def _cfg(**overrides: Any) -> EffectiveRedactionConfig:
    base = EffectiveRedactionConfig(
        enabled=True,
        enabled_categories={"pii"},
        pii_entities={"PHONE_NUMBER", "PERSON"},
        style="label",
    )
    return replace(base, **overrides)


def test_masks_every_wanted_pii_span():
    masked, applied = RedactionService.mask_segment(TEXT, [PHONE, PERSON], None, _cfg())
    assert "Bob" not in masked
    assert "555-1234" not in masked
    assert masked.startswith("call ")
    assert masked.endswith(" now darn")
    assert sorted(s["entity_type"] for s in applied) == ["PERSON", "PHONE_NUMBER"]


def test_master_switch_off_returns_the_text_untouched():
    assert RedactionService.mask_segment(TEXT, [PHONE], None, _cfg(enabled=False)) == (TEXT, [])


def test_empty_text_returns_untouched():
    assert RedactionService.mask_segment("", [PHONE], None, _cfg()) == ("", [])


def test_pii_entity_not_wanted_is_left_clear():
    masked, applied = RedactionService.mask_segment(
        TEXT, [PHONE, PERSON], None, _cfg(pii_entities={"PHONE_NUMBER"})
    )
    assert "Bob" in masked
    assert "555-1234" not in masked
    assert [s["entity_type"] for s in applied] == ["PHONE_NUMBER"]


def test_allowlisted_word_is_never_masked():
    masked, applied = RedactionService.mask_segment(
        TEXT, [PHONE, PERSON], None, _cfg(allowlist=[" BOB "])
    )
    assert "Bob" in masked
    assert [s["entity_type"] for s in applied] == ["PHONE_NUMBER"]


def test_custom_words_are_matched_at_read_time():
    masked, applied = RedactionService.mask_segment(
        TEXT, [], None, _cfg(enabled_categories={"custom"}, custom_words=["darn"])
    )
    assert "darn" not in masked
    assert [s["category"] for s in applied] == ["custom"]


def test_custom_words_need_the_custom_category():
    masked, applied = RedactionService.mask_segment(
        TEXT, [], None, _cfg(enabled_categories={"pii"}, custom_words=["darn"])
    )
    assert (masked, applied) == (TEXT, [])


def test_revealed_category_stays_clear():
    masked, applied = RedactionService.mask_segment(TEXT, [PHONE, PERSON], None, _cfg(), {"pii"})
    assert (masked, applied) == (TEXT, [])


@pytest.mark.parametrize(
    ("toxicity", "categories", "expected"),
    [
        ({"toxic": 0.8}, {"toxicity"}, True),
        ({"toxic": 0.7}, {"toxicity"}, True),
        ({"toxic": 0.6}, {"toxicity"}, False),
        ({"toxic": 0.9}, {"pii"}, False),
        (None, {"toxicity"}, False),
        ({}, {"toxicity"}, False),
    ],
)
def test_is_segment_toxic_reads_the_threshold(toxicity, categories, expected):
    cfg = _cfg(enabled_categories=categories, toxicity_threshold=0.7)
    assert RedactionService.is_segment_toxic(toxicity, cfg) is expected
