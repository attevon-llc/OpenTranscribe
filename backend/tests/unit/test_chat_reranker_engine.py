"""The chat reranker scores through the engine's ``Text.Rerank`` (RF-R2), never in this process.

Against an in-process engine on a real gRPC channel (``tests/unit/support/_engine_fakes.py``):

* the pairs go in calls of at most 64 passages, each cut to 2,000 code points client-side,
  because the engine answers a longer text with INVALID_ARGUMENT instead of truncating;
* the hits come back ordered by the engine's logits, each carrying its logit as ``score``;
* an engine that is absent, unreachable, or does not serve the role or the model leaves the
  pool in retrieval order (the "no rerank" degrade) and says so in a WARNING;
* the start-up probe that replaced the CrossEncoder warm-up reports a missing reranker at
  ERROR level, so an outage is visible before the first chat meets it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import grpc
import pytest

from app.core import chat_defaults
from app.engine_client import client as engine_client
from app.engine_client import text as text_mod
from app.engine_client._gen import engine_pb2 as pb
from app.services.chat import reranker
from app.services.chat import reranker_probe
from tests.unit.support._engine_fakes import FakeEngine
from tests.unit.support._engine_fakes import serve

pytestmark = pytest.mark.unit

EN = chat_defaults.CHAT_RERANKER_MODEL
MULTI = chat_defaults.CHAT_RERANKER_MODEL_MULTILINGUAL


@dataclass
class _Hit:
    content: str
    score: float = 0.0
    language: str = "en"


def _wire(monkeypatch, fake: FakeEngine):
    server, target = serve(fake)
    client = engine_client.EngineClient(target, headers=lambda: {"Authorization": "Bearer abc"})
    monkeypatch.setattr(text_mod, "get_client", lambda: client)
    monkeypatch.setattr(text_mod, "engine_registered", lambda: True)
    return server, client


@pytest.fixture
def engine(monkeypatch):
    """A fake engine serving ``text.rerank`` with both reranker models loaded."""
    fake = FakeEngine()
    fake.features = [*fake.features, "text.rerank"]
    fake.loaded_models = [EN, MULTI]
    server, client = _wire(monkeypatch, fake)
    yield fake
    client.close()
    server.stop(0)


def _by_length(request, context):
    # Longer passage = more relevant, so the expected order is easy to read off.
    return pb.RerankResponse(model_revision="r1", logits=[float(len(p)) for p in request.passages])


def test_hits_are_reordered_by_the_engine_logits_and_carry_them_as_score(engine):
    engine.rerank_script = _by_length
    hits = [_Hit("a"), _Hit("ccc"), _Hit("bb")]

    out = reranker.rerank("budget?", hits)

    assert [h.content for h in out] == ["ccc", "bb", "a"]
    assert [h.score for h in out] == [3.0, 2.0, 1.0]
    (request,) = engine.text_requests
    assert request.model_id == EN
    assert request.query == "budget?"
    assert request.priority == pb.PRIORITY_INTERACTIVE
    assert "text.rerank" in request.required_features


def test_passages_go_in_calls_of_at_most_64(engine):
    engine.rerank_script = _by_length
    hits = [_Hit("x" * (i + 1)) for i in range(150)]

    out = reranker.rerank("q", hits, max_pairs=150)

    assert [len(r.passages) for r in engine.text_requests] == [64, 64, 22]
    assert [len(h.content) for h in out] == list(range(150, 0, -1))


def test_each_passage_and_the_query_are_cut_to_2000_code_points(engine):
    engine.rerank_script = _by_length
    # Astral-plane characters: 2,000 code points is 4,000 UTF-16 units and 8,000 UTF-8 bytes,
    # so a cut by bytes or by UTF-16 units would show here.
    long = "\U0001f600" * 2500
    reranker.rerank(long, [_Hit(long), _Hit("short")])

    (request,) = engine.text_requests
    assert len(request.query) == 2000
    assert [len(p) for p in request.passages] == [2000, 5]


def test_only_the_head_is_scored_and_the_tail_keeps_retrieval_order(engine):
    engine.rerank_script = _by_length
    hits = [_Hit("a"), _Hit("bb"), _Hit("z"), _Hit("y")]

    out = reranker.rerank("q", hits, max_pairs=2)

    assert [h.content for h in out] == ["bb", "a", "z", "y"]
    assert len(engine.text_requests[0].passages) == 2


def test_a_non_english_pool_uses_the_multilingual_model_when_enabled(engine):
    engine.rerank_script = _by_length
    hits = [_Hit("uno", language="es"), _Hit("dos dos", language="es")]

    reranker.rerank("q", hits, multilingual_enabled=True)

    assert engine.text_requests[0].model_id == MULTI


def test_an_engine_without_the_role_leaves_retrieval_order_with_a_warning(monkeypatch, caplog):
    fake = FakeEngine()  # no text.rerank feature
    server, client = _wire(monkeypatch, fake)
    try:
        hits = [_Hit("a"), _Hit("bb")]
        with caplog.at_level(logging.WARNING, logger=reranker.__name__):
            out = reranker.rerank("q", hits)
    finally:
        client.close()
        server.stop(0)

    assert out is hits
    assert fake.text_requests == [], "nothing may be sent to an engine that lacks the role"
    assert any("text.rerank" in r.getMessage() for r in caplog.records)


def test_an_engine_without_the_model_leaves_retrieval_order(engine, caplog):
    engine.loaded_models = []
    hits = [_Hit("a"), _Hit("bb")]
    with caplog.at_level(logging.WARNING, logger=reranker.__name__):
        out = reranker.rerank("q", hits)
    assert out is hits
    assert engine.text_requests == []
    assert any(EN in r.getMessage() for r in caplog.records)


def test_an_engine_error_mid_call_leaves_retrieval_order(engine, caplog):
    def _boom(request, context):
        context.abort(grpc.StatusCode.INTERNAL, "kernel fault")

    engine.rerank_script = _boom
    hits = [_Hit("a"), _Hit("bb")]
    with caplog.at_level(logging.WARNING, logger=reranker.__name__):
        out = reranker.rerank("q", hits)
    assert out is hits
    assert [h.score for h in hits] == [0.0, 0.0], "a failed rerank must not touch the scores"
    assert caplog.records


def test_no_engine_on_the_deployment_leaves_retrieval_order(monkeypatch, caplog):
    monkeypatch.setattr(text_mod, "engine_registered", lambda: False)
    hits = [_Hit("a"), _Hit("bb")]
    with caplog.at_level(logging.WARNING, logger=reranker.__name__):
        out = reranker.rerank("q", hits)
    assert out is hits
    assert any("no engine" in r.getMessage() for r in caplog.records)


# ---- the start-up capability probe -----------------------------------------------------


def test_the_probe_reports_a_served_reranker(engine):
    assert reranker_probe.probe_reranker() is True


def test_the_probe_reports_a_missing_reranker_at_error_level(monkeypatch, caplog):
    fake = FakeEngine()
    server, client = _wire(monkeypatch, fake)
    try:
        with caplog.at_level(logging.ERROR, logger=reranker_probe.__name__):
            assert reranker_probe.probe_reranker() is False
    finally:
        client.close()
        server.stop(0)
    assert [r for r in caplog.records if r.levelno == logging.ERROR]


def test_the_probe_is_skipped_when_reranking_is_off(monkeypatch):
    monkeypatch.setattr(reranker_probe, "rerank_enabled", lambda session_factory=None: False)
    monkeypatch.setattr(
        reranker_probe, "probe_reranker", lambda: pytest.fail("probed with reranking off")
    )
    thread = reranker_probe.start_reranker_probe()
    thread.join(timeout=5)
    assert not thread.is_alive()
