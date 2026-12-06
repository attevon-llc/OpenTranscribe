"""Toxicity detector over the engine (``Text.Classify``).

Against a fake engine (``fixtures/fake_text_engine``): which model a language selects, the
score dict stored on ``transcript_segment.toxicity`` (every label lower-cased, a ``toxic``
summary, the model name), blanks, batching, and the three outcomes. Whether the REAL model
ranks a toxic segment above a benign one is proven against the engine
(``tests/integration/test_redaction_engine_live.py``).
"""

from __future__ import annotations

import pytest

from app.core import redaction_defaults
from app.engine_client import errors
from app.services.redaction.detectors import DetectorUnavailableError
from app.services.redaction.detectors import toxicity

EN = redaction_defaults.REDACTION_TOXICITY_MODEL_EN
MULTI = redaction_defaults.REDACTION_TOXICITY_MODEL_MULTI


def _scores(model_id: str, text: str) -> dict[str, float]:
    toxic = 0.97 if "idiot" in text else 0.02
    return {"TOXIC": toxic, "insult": toxic / 2}


def test_the_score_dict_keeps_every_label_and_names_the_model(fake_text_engine):
    fake_text_engine.classifier = _scores

    scores = toxicity.score_text("You are an idiot and I hate you people.")

    assert scores == {
        "toxic": pytest.approx(0.97),
        "insult": pytest.approx(0.485),
        "model": EN,
    }


def test_a_non_english_language_selects_the_multilingual_model(fake_text_engine):
    toxicity.score_texts(["hola"], "es")
    toxicity.score_texts(["hello"], "en")

    assert [r.model_id for r, _ in fake_text_engine.classify_requests] == [MULTI, EN]


def test_blanks_score_none_and_are_never_sent(fake_text_engine):
    fake_text_engine.classifier = _scores

    out = toxicity.score_texts(["", "you idiot", "  "], "en")

    assert out[0] is None and out[2] is None
    assert out[1] is not None and out[1]["toxic"] == pytest.approx(0.97)
    ((request, _timeout),) = fake_text_engine.classify_requests
    assert list(request.texts) == ["you idiot"]


def test_long_segments_are_cut_to_the_contract_bound(fake_text_engine):
    toxicity.score_texts(["x" * 5000], "en")
    ((request, _timeout),) = fake_text_engine.classify_requests
    assert len(request.texts[0]) == 2000


def test_more_than_64_segments_come_back_aligned(fake_text_engine):
    fake_text_engine.classifier = _scores
    texts = ["fine"] * 70 + ["idiot"]

    out = toxicity.score_texts(texts, "en")

    assert len(fake_text_engine.classify_requests) == 2
    assert [s["toxic"] for s in out if s] == [pytest.approx(0.02)] * 70 + [pytest.approx(0.97)]


def test_a_model_the_engine_does_not_serve_is_unavailable(fake_text_engine):
    fake_text_engine.models.discard(MULTI)

    with pytest.raises(DetectorUnavailableError):
        toxicity.score_texts(["hola"], "es")
    assert fake_text_engine.classify_requests == []


def test_a_failed_call_propagates_and_is_not_unavailable(fake_text_engine):
    """It ran and failed: worth re-running, so never the unavailable outcome."""

    def _broken(_model_id: str, _text: str) -> dict[str, float]:
        raise RuntimeError("encoder exploded")

    fake_text_engine.classifier = _broken

    with pytest.raises(errors.EngineError) as raised:
        toxicity.score_text("hello")
    assert not isinstance(raised.value, DetectorUnavailableError)
