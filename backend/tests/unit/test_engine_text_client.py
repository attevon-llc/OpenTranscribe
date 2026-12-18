"""``engine_client.text``: ``Text.DetectPii`` and ``Text.Classify`` over the process's one
``EngineClient``, against an in-process engine on a real gRPC channel.

The redaction detectors read only two things from this module: rows, and whether the engine
could look at all (:class:`TextUnavailableError`). These tests pin both, and the GLiNER rule:
``pii_use_gliner`` against an engine that does not serve the span model fails closed before
anything is sent, never as a patterns-only answer.
"""

from __future__ import annotations

import grpc
import pytest
from google.protobuf import any_pb2
from google.rpc import error_details_pb2
from google.rpc import status_pb2
from grpc_status import rpc_status

from app.engine_client import client as engine_client
from app.engine_client import errors
from app.engine_client import text as text_mod
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.text import TextUnavailableError
from tests.unit.support._engine_fakes import FakeEngine
from tests.unit.support._engine_fakes import serve

pytestmark = pytest.mark.unit

GLINER = "knowledgator/gliner-pii-base-v1.0"
TOXIC = "unitary/toxic-bert"


@pytest.fixture
def engine(monkeypatch):
    """A fake engine serving PII and classification, and ``text`` wired to a real client."""
    fake = FakeEngine()
    fake.features = [*fake.features, "text.pii", "text.classify"]
    fake.loaded_models = [TOXIC]
    server, target = serve(fake)
    client = engine_client.EngineClient(target, headers=lambda: {"Authorization": "Bearer abc"})
    monkeypatch.setattr(text_mod, "get_client", lambda: client)
    monkeypatch.setattr(text_mod, "engine_registered", lambda: True)
    yield fake
    client.close()
    server.stop(0)


def _abort(code: grpc.StatusCode, reason: str | None = None):
    def script(request, context):
        details = []
        if reason is not None:
            packed = any_pb2.Any()
            packed.Pack(error_details_pb2.ErrorInfo(reason=f"ERROR_REASON_{reason}"))
            details.append(packed)
        context.abort_with_status(
            rpc_status.to_status(
                status_pb2.Status(code=code.value[0], message="refused", details=details)
            )
        )

    return script


def _pii(*rows_per_text: list[tuple[str, int, int, float]]) -> pb.DetectPiiResponse:
    return pb.DetectPiiResponse(
        pii_revision="ot-pii-1+presidio-analyzer-2.2.366+en_core_web_sm-3.8.0",
        items=[
            pb.TextSpans(
                spans=[
                    pb.TextSpan(start=s, end=e, entity=ent, score=sc, recognizer="R")
                    for ent, s, e, sc in rows
                ]
            )
            for rows in rows_per_text
        ],
    )


def test_detect_pii_sends_english_at_the_given_class_and_returns_raw_rows(engine):
    engine.pii_script = lambda request, context: _pii(
        [("PHONE_NUMBER", 11, 23, 0.75)], [("PERSON", 0, 4, 0.85)]
    )
    result = text_mod.detect_pii(
        ["call me on 555-867-5309", "Jane went home"],
        ner_model_id=None,
        priority=text_mod.BULK,
        timeout_s=5.0,
    )
    (request,) = engine.text_requests
    assert list(request.texts) == ["call me on 555-867-5309", "Jane went home"]
    assert request.language == "en"
    assert request.priority == pb.PRIORITY_BULK
    assert not request.use_ner and request.ner_model_id == ""
    assert list(request.required_features) == ["text.pii"]
    assert result.revision.startswith("ot-pii-1")
    assert [[(r.entity, r.start, r.end) for r in item] for item in result.items] == [
        [("PHONE_NUMBER", 11, 23)],
        [("PERSON", 0, 4)],
    ]


def test_more_than_64_texts_go_in_several_calls_and_come_back_in_order(engine):
    texts = [f"t{i}" for i in range(130)]
    engine.pii_script = lambda request, context: _pii(
        *[[("X", 0, len(t), 1.0)] for t in request.texts]
    )
    result = text_mod.detect_pii(texts, ner_model_id=None, priority=text_mod.BULK, timeout_s=5.0)
    assert [len(r.texts) for r in engine.text_requests] == [64, 64, 2]
    assert [item[0].end for item in result.items] == [len(t) for t in texts]


def test_a_text_over_the_contract_bound_is_refused_before_sending(engine):
    with pytest.raises(ValueError):
        text_mod.detect_pii(["x" * 2001], ner_model_id=None, priority=text_mod.BULK, timeout_s=5.0)
    assert engine.text_requests == []


def test_gliner_is_requested_through_use_ner_when_the_engine_serves_it(engine):
    engine.loaded_models = [TOXIC, GLINER]
    text_mod.detect_pii(["Ana"], ner_model_id=GLINER, priority=text_mod.BULK, timeout_s=5.0)
    (request,) = engine.text_requests
    assert request.use_ner and request.ner_model_id == GLINER


def test_gliner_not_served_fails_closed_and_sends_nothing(engine):
    """Never a patterns-only answer under the GLiNER setting: the span model is required."""
    with pytest.raises(TextUnavailableError) as raised:
        text_mod.detect_pii(["Ana"], ner_model_id=GLINER, priority=text_mod.BULK, timeout_s=5.0)
    assert raised.value.reason == "MODEL_NOT_SERVED"
    assert engine.text_requests == []


def test_a_role_the_engine_does_not_advertise_is_unavailable(engine):
    engine.features = [f for f in engine.features if f != "text.pii"]
    with pytest.raises(TextUnavailableError) as raised:
        text_mod.detect_pii(["a"], ner_model_id=None, priority=text_mod.BULK, timeout_s=5.0)
    assert raised.value.reason == "UNKNOWN_FEATURE"
    assert engine.text_requests == []


def test_no_engine_registered_is_unavailable(engine, monkeypatch):
    monkeypatch.setattr(text_mod, "engine_registered", lambda: False)
    with pytest.raises(TextUnavailableError):
        text_mod.detect_pii(["a"], ner_model_id=None, priority=text_mod.BULK, timeout_s=5.0)
    assert engine.capacity_calls == 0


def test_an_unreachable_engine_is_unavailable(monkeypatch):
    client = engine_client.EngineClient("127.0.0.1:1", headers=dict)
    monkeypatch.setattr(text_mod, "get_client", lambda: client)
    monkeypatch.setattr(text_mod, "engine_registered", lambda: True)
    try:
        with pytest.raises(TextUnavailableError):
            text_mod.require(text_mod.FEATURE_PII)
    finally:
        client.close()


def test_model_not_served_at_call_time_is_unavailable(engine):
    """An engine restarted with other models answers MODEL_NOT_SERVED: still "could not look"."""
    engine.loaded_models = [TOXIC, GLINER]
    engine.pii_script = _abort(grpc.StatusCode.FAILED_PRECONDITION, "MODEL_NOT_SERVED")
    with pytest.raises(TextUnavailableError):
        text_mod.detect_pii(["a"], ner_model_id=GLINER, priority=text_mod.BULK, timeout_s=5.0)


def test_a_failed_call_propagates_as_a_failure_not_unavailability(engine):
    engine.pii_script = _abort(grpc.StatusCode.INTERNAL)
    with pytest.raises(errors.EngineInternalError) as raised:
        text_mod.detect_pii(["a"], ner_model_id=None, priority=text_mod.BULK, timeout_s=5.0)
    assert not isinstance(raised.value, TextUnavailableError)


def test_a_reply_that_does_not_align_with_the_texts_is_a_failure(engine):
    engine.pii_script = lambda request, context: _pii([])
    with pytest.raises(errors.EngineError) as raised:
        text_mod.detect_pii(["a", "b"], ner_model_id=None, priority=text_mod.BULK, timeout_s=5.0)
    assert not isinstance(raised.value, TextUnavailableError)


def test_a_refused_admission_is_retried_by_the_channel(engine):
    """``RESOURCE_EXHAUSTED`` (a full class queue) is retried by gRPC's own retry policy."""
    calls: list[int] = []
    busy = _abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "QUEUE_FULL")

    def script(request, context):
        calls.append(1)
        if len(calls) == 1:
            busy(request, context)
        return _pii([])

    engine.pii_script = script
    result = text_mod.detect_pii(["a"], ner_model_id=None, priority=text_mod.BULK, timeout_s=10.0)
    assert result.items == [[]]
    assert len(calls) == 2


def test_classify_returns_every_label_score_per_text(engine):
    engine.classify_script = lambda request, context: pb.ClassifyResponse(
        model_revision="rev",
        items=[pb.LabelScores(scores={"toxic": 0.9, "insult": 0.2}) for _ in request.texts],
    )
    result = text_mod.classify(TOXIC, ["you idiot"], priority=text_mod.INTERACTIVE, timeout_s=5.0)
    (request,) = engine.text_requests
    assert request.model_id == TOXIC
    assert request.priority == pb.PRIORITY_INTERACTIVE
    assert list(request.required_features) == ["text.classify"]
    assert result.items == [{"toxic": pytest.approx(0.9), "insult": pytest.approx(0.2)}]


def test_classify_with_a_model_the_engine_does_not_serve_is_unavailable(engine):
    with pytest.raises(TextUnavailableError):
        text_mod.classify(
            "unitary/multilingual-toxic-xlm-roberta",
            ["a"],
            priority=text_mod.BULK,
            timeout_s=5.0,
        )
    assert engine.text_requests == []
