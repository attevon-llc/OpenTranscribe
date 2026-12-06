"""PII detector over the engine: the app's half of PII detection.

The engine returns Presidio's raw rows (``Text.DetectPii``); this module pins what the app does
with them, against a fake engine (``fixtures/fake_text_engine``): the 2,000-character chunks
sent as separate texts and shifted back, the ``_ENTITY_MAP`` relabelling, the ``pii_entities``
and ``pii_confidence`` filters, word mapping, the analyzer revision stored on each span, and
the name backend the GLiNER setting selects. Whether the REAL analyzer finds real entities is
proven against the engine (``tests/integration/test_redaction_engine_live.py``); that the rows
it returns are v0.7.0's is the engine's parity suite (``engine/crates/ot-pii/tests``).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.services.redaction.config import detection_config_for_all
from app.services.redaction.detectors import pii_engine
from tests.fixtures.fake_text_engine import PII_REVISION
from tests.fixtures.fake_text_engine import FakeTextEngine
from tests.fixtures.fake_text_engine import install_fake_text_engine

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "redaction"


@pytest.fixture(scope="module")
def segments() -> list[dict]:
    segs: list[dict] = json.loads((FIXTURES / "segments.json").read_text())
    return segs


def _entity_types(spans) -> set[str]:
    return {s.entity_type for s in spans}


def test_email_and_name(fake_text_engine, segments):
    spans = pii_engine.detect_pii(segments[1]["text"], None, detection_config_for_all())
    assert _entity_types(spans) == {"EMAIL", "NAME"}


def test_phone_and_ssn(fake_text_engine, segments):
    spans = pii_engine.detect_pii(segments[2]["text"], None, detection_config_for_all())
    assert _entity_types(spans) == {"PHONE", "SSN"}


def test_credit_card(fake_text_engine, segments):
    spans = pii_engine.detect_pii(segments[3]["text"], None, detection_config_for_all())
    assert "CREDIT_CARD" in _entity_types(spans)


def test_offsets_slice_back(fake_text_engine, segments):
    text = segments[2]["text"]
    spans = pii_engine.detect_pii(text, None, detection_config_for_all())
    # Zero spans would run the loop zero times and pass (issue #431).
    assert spans, "detector returned no spans — the offset invariant below would be vacuous"
    for s in spans:
        assert 0 <= s.char_start < s.char_end <= len(text)
        assert text[s.char_start : s.char_end] in ("555-123-4567", "123-45-6789")


def test_each_chunk_is_its_own_text_and_offsets_shift_back(fake_text_engine):
    phone = "555-867-5309"
    text = ("filler word " * 175) + f"call {phone} now " + ("tail " * 400)
    assert len(text) > 4000, "the text must span three 2,000-character chunks"

    spans = pii_engine.detect_pii(text, None, detection_config_for_all())

    ((request, _timeout),) = fake_text_engine.pii_requests
    assert [len(t) for t in request.texts] == [2000, 2000, len(text) - 4000]
    assert "".join(request.texts) == text
    assert [text[s.char_start : s.char_end] for s in spans] == [phone]


def test_the_entity_map_and_both_filters_apply(monkeypatch):
    rows = [
        ("PERSON", 0, 4, 0.85),  # -> NAME
        ("GPE", 9, 15, 0.85),  # -> LOCATION
        ("US_SSN", 16, 27, 0.3),  # below the confidence floor
        ("DATE_TIME", 28, 33, 0.85),  # not an app entity at all
    ]
    install_fake_text_engine(monkeypatch, FakeTextEngine(analyzer=lambda _text: rows))
    text = "Jane in Boston 123-45-6789 today"
    cfg = {**detection_config_for_all(), "pii_confidence": 0.5, "pii_entities": ["NAME"]}

    spans = pii_engine.detect_pii(text, None, cfg)

    assert [(s.entity_type, s.char_start, s.char_end) for s in spans] == [("NAME", 0, 4)]


def test_words_and_the_revision_are_stored_with_each_span(fake_text_engine):
    text = "call 555-867-5309 now"
    words = [{"word": w, "start": i, "end": i + 1} for i, w in enumerate(text.split())]

    (span,) = pii_engine.detect_pii(text, words, detection_config_for_all())

    assert (span.word_start, span.word_end) == (1, 1)
    assert span.detector == "presidio"
    assert span.revision == PII_REVISION
    assert span.model_dump()["revision"] == PII_REVISION


def test_the_default_name_backend_is_the_configured_one(fake_text_engine):
    """``pii_use_gliner`` absent from the config falls back to ``REDACTION_PII_USE_GLINER``."""
    from app.core.config import settings

    cfg = {k: v for k, v in detection_config_for_all().items() if k != "pii_use_gliner"}
    if settings.REDACTION_PII_USE_GLINER:
        fake_text_engine.models.add(pii_engine._ner_model({"pii_use_gliner": True}) or "")
    pii_engine.detect_pii("Jane Doe", None, cfg)

    ((request, _timeout),) = fake_text_engine.pii_requests
    assert request.use_ner is bool(settings.REDACTION_PII_USE_GLINER)


def test_blank_text_sends_nothing(fake_text_engine):
    assert pii_engine.detect_pii("   ", None, detection_config_for_all()) == []
    assert pii_engine.detect_pii_batch([("", None), (" ", None)], {}) == [[], []]
    assert fake_text_engine.pii_requests == []
