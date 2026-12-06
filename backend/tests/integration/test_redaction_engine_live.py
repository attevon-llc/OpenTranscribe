"""The redaction detectors against the REAL engine (``Text.DetectPii``, ``Text.Classify``).

The unit suites drive the detectors against a fake engine; this is the one place the real
analyzer and the real toxicity model are asked. It needs a stack started with the engine
(``OT_ENGINE_INTERNAL_SECRET_FILE`` set, ``DIAR_NATIVE_URL`` reaching it) and FAILS without one:
v0.8.0 has no redaction without the engine, so an absent engine is a broken stack, not a skip.

    cd backend && pytest -m integration tests/integration/test_redaction_engine_live.py -v
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "redaction"

#: ``ot_pii::PII_REVISION`` (engine/crates/ot-pii/src/lib.rs), the analyzer every span names.
PII_REVISION = "ot-pii-1+presidio-analyzer-2.2.366+en_core_web_sm-3.8.0"


@pytest.fixture(scope="module")
def segments() -> list[dict]:
    from app.engine_client.client import engine_registered

    assert engine_registered(), (
        "no engine is registered in this environment (OT_ENGINE_INTERNAL_SECRET_FILE); "
        "start the stack with the engine"
    )
    segs: list[dict] = json.loads((FIXTURES / "segments.json").read_text())
    return segs


def _cfg() -> dict:
    from app.services.redaction.config import detection_config_for_all

    return {**detection_config_for_all(), "pii_use_gliner": False}


def _types(spans) -> set[str]:
    return {s.entity_type for s in spans}


def test_the_engine_finds_email_and_name(segments):
    from app.services.redaction.detectors import pii_engine

    spans = pii_engine.detect_pii(segments[1]["text"], None, _cfg())
    assert {"EMAIL", "NAME"} <= _types(spans)
    assert {s.revision for s in spans} == {PII_REVISION}


def test_the_engine_finds_phone_and_ssn_and_offsets_slice_back(segments):
    from app.services.redaction.detectors import pii_engine

    text = segments[2]["text"]
    spans = pii_engine.detect_pii(text, None, _cfg())
    assert {"PHONE", "SSN"} <= _types(spans)
    assert {text[s.char_start : s.char_end] for s in spans} >= {"555-123-4567", "123-45-6789"}


def test_the_engine_finds_a_credit_card(segments):
    from app.services.redaction.detectors import pii_engine

    assert "CREDIT_CARD" in _types(pii_engine.detect_pii(segments[3]["text"], None, _cfg()))


def test_a_repeated_name_is_found_once_per_text_as_v070_did():
    """The once-per-document property the per-snippet / per-leaf callers rely on."""
    from app.services.redaction.detectors import pii_engine

    texts = [
        ("Yeah — Talia Yarrow looked at it. The index-freshness is the thing driving it.", None),
        ("Yeah — Talia Yarrow looked at it. hmm The storage-footprint is the thing.", None),
    ]
    per_text = pii_engine.detect_pii_batch(texts, _cfg())
    assert len(per_text) == 2
    assert all("NAME" in _types(spans) for spans in per_text), per_text


def test_toxicity_ranks_an_insult_above_a_benign_segment(segments):
    from app.core import redaction_defaults
    from app.services.redaction.detectors import toxicity

    toxic, benign = toxicity.score_texts([segments[4]["text"], segments[1]["text"]], "en")
    assert toxic is not None and benign is not None
    assert toxic["model"] == redaction_defaults.REDACTION_TOXICITY_MODEL_EN
    assert 0.0 <= benign["toxic"] < toxic["toxic"] <= 1.0


def test_gliner_is_either_served_and_finds_a_name_or_refused(segments):
    """Never a patterns-only answer under the GLiNER setting (RF-E4 may not have shipped)."""
    from app.engine_client import text as text_client
    from app.services.redaction.detectors import DetectorUnavailableError
    from app.services.redaction.detectors import pii_engine

    cfg = {**_cfg(), "pii_use_gliner": True}
    gliner = pii_engine._ner_model(cfg)
    if gliner in text_client.get_client().served_models():
        assert "NAME" in _types(pii_engine.detect_pii(segments[1]["text"], None, cfg))
    else:
        with pytest.raises(DetectorUnavailableError):
            pii_engine.detect_pii(segments[1]["text"], None, cfg)
