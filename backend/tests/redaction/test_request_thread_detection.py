"""Detection on a request thread: no model in this process, the engine at the interactive class.

Until v0.8.0 a request thread could BUILD a detector model (~10 s of Presidio, ~12 s of
toxic-bert) and ``detectors.no_model_load`` refused that build, handing the file to the worker
(LOADRUN2 R4). The models now run in the engine, so the request thread makes a bounded call
instead. These tests pin what replaced the guard:

* the request-thread paths ask the engine at the ``INTERACTIVE`` class with the short deadline,
  and a worker scan at ``BULK`` with the long one;
* no model library is imported by detection at all;
* every request-thread caller still fails CLOSED when the engine cannot run the detector;
* a segment edit still queues analytics instead of computing them.
"""

from __future__ import annotations

import sys
from typing import cast

import pytest
from sqlalchemy.orm import Session

from app.core import redaction_defaults
from app.engine_client._gen import engine_pb2 as pb
from app.models.media import MediaFile
from app.models.transcript_segment import TranscriptSegment
from app.services.redaction.detectors import pii_engine
from app.services.redaction.detectors import toxicity
from app.services.redaction.service import RedactionService
from tests.fixtures.fake_text_engine import install_no_engine

PII_TEXT = "call 555-867-5309"


def test_request_thread_detection_calls_the_engine_interactively(fake_text_engine):
    failures: list[str] = []
    spans, scores = RedactionService.detect_segment_spans(
        PII_TEXT, None, {"language": "en"}, failures=failures
    )

    assert failures == []
    assert [s["entity_type"] for s in spans] == ["PHONE"]
    assert scores is not None and scores["model"] == redaction_defaults.REDACTION_TOXICITY_MODEL_EN
    ((pii_request, pii_timeout),) = fake_text_engine.pii_requests
    ((tox_request, tox_timeout),) = fake_text_engine.classify_requests
    assert pii_request.priority == tox_request.priority == pb.PRIORITY_INTERACTIVE
    assert pii_timeout == tox_timeout == redaction_defaults.REDACTION_ENGINE_TIMEOUT_INTERACTIVE_S


def test_a_worker_scan_calls_the_engine_at_the_bulk_class(fake_text_engine):
    pii_engine.detect_pii_batch([(PII_TEXT, None)], {})
    toxicity.score_texts([PII_TEXT], "en")

    ((pii_request, pii_timeout),) = fake_text_engine.pii_requests
    ((tox_request, tox_timeout),) = fake_text_engine.classify_requests
    assert pii_request.priority == tox_request.priority == pb.PRIORITY_BULK
    assert pii_timeout == tox_timeout == redaction_defaults.REDACTION_ENGINE_TIMEOUT_BULK_S


def test_detection_imports_no_model_library(fake_text_engine, monkeypatch):
    """A ``None`` entry in ``sys.modules`` makes any import of that name raise ImportError."""
    for name in ("presidio_analyzer", "spacy", "gliner", "transformers", "torch"):
        monkeypatch.setitem(sys.modules, name, None)

    failures: list[str] = []
    spans, scores = RedactionService.detect_segment_spans(
        PII_TEXT, None, {"language": "en"}, failures=failures
    )

    assert failures == []
    assert spans and scores is not None


def test_edit_redetect_with_no_engine_marks_the_file_stale(monkeypatch):
    install_no_engine(monkeypatch)
    marked: list[list[str]] = []

    def _mark(_db, _mf, detectors: list[str]) -> str:
        marked.append(detectors)
        return "stale"

    monkeypatch.setattr(RedactionService, "_mark_redaction_stale", staticmethod(_mark))

    class _Seg:
        text = "hello there"
        words = None
        redactions = None
        toxicity = None

    class _File:
        language = "en"
        id = 1
        user_id = 1

    assert (
        RedactionService.redetect_edited_segment(
            cast(Session, None), cast(MediaFile, _File()), cast(TranscriptSegment, _Seg())
        )
        == "stale"
    )
    assert marked and "pii" in marked[0]


def test_segment_edit_queues_analytics_instead_of_computing_it():
    import ast
    import inspect

    from app.api.endpoints.files import crud

    calls = {
        n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
        for n in ast.walk(ast.parse(inspect.getsource(crud)))
        if isinstance(n, ast.Call)
    }
    assert "refresh_analytics" not in calls
    assert "dispatch_analytics" in calls


# ---- every request-thread caller fails CLOSED when the engine cannot run the detector ----


def _cfg(categories=("pii",)):
    from app.core.redaction_config import EffectiveRedactionConfig

    return EffectiveRedactionConfig(
        enabled=True,
        enabled_categories=set(categories),
        pii_entities=set(redaction_defaults.REDACTION_PII_ENTITIES),
    )


@pytest.fixture
def no_engine(monkeypatch):
    install_no_engine(monkeypatch)


def test_chat_input_masking_drops_the_chunk_when_pii_detector_is_unavailable(no_engine):
    from app.services.chat.redactor import _mask_inline

    assert _mask_inline(PII_TEXT, _cfg()) == ""


def test_chat_output_masking_withholds_the_span_when_pii_detector_is_unavailable(no_engine):
    from app.services.chat.output_redactor import OutputRedactor

    red = OutputRedactor(_cfg())
    out = red.mask(PII_TEXT)
    assert out == redaction_defaults.REDACTION_LLM_FAILSAFE_TEXT
    assert "555" not in out


def test_snippet_masking_raises_unavailable_when_pii_detector_is_unavailable(no_engine):
    from app.services.search import snippet_redaction

    with pytest.raises(snippet_redaction.SnippetMaskingUnavailableError):
        snippet_redaction.mask_snippets([PII_TEXT], _cfg())


def test_chat_input_masking_masks_through_a_serving_engine(fake_text_engine):
    """CONTROL for the three above: the same call with the engine up masks, not drops."""
    from app.services.chat.redactor import _mask_inline

    masked = _mask_inline(PII_TEXT, _cfg())
    assert "555-867-5309" not in masked
    assert "[PHONE]" in masked
