"""The chat reranker against the REAL engine (``Text.Rerank``, RF-R2).

``tests/unit/chat/test_chat_reranker_engine.py`` drives ``reranker.rerank`` against a fake engine;
this is the one place the real cross-encoder is asked. It replaces the v0.7.0 check that the
thread-capped in-process ``CrossEncoder`` scored like the uncapped one: the model no longer runs
in this process, so what is left to prove is that the engine serves it, orders an answering
passage above unrelated ones, and accepts a passage longer than its 2,000 code point bound once
the client has cut it. Score parity with the Python model is the engine's own oracle
(``scripts/bench/model_parity/oracle_rerank.py``).

Needs a stack started with the engine and its ``rerank-en`` set verified; FAILS without one:
v0.8.0 has no reranking outside the engine, so an absent engine is a broken stack, not a skip.

    cd backend && pytest -m integration tests/integration/test_reranker_engine_live.py -v
"""

from __future__ import annotations

import math

import pytest

pytestmark = pytest.mark.integration


class _Hit:
    def __init__(self, content: str) -> None:
        self.content = content
        self.score = 0.0
        self.language = "en"


@pytest.fixture(scope="module", autouse=True)
def _engine_serves_the_reranker() -> None:
    from app.engine_client.client import engine_registered
    from app.services.chat.reranker_probe import probe_reranker

    assert engine_registered(), (
        "no engine is registered in this environment (OT_ENGINE_INTERNAL_SECRET_FILE); "
        "start the stack with the engine"
    )
    assert probe_reranker(), "the engine does not serve text.rerank with the English model"


def test_the_answering_passage_is_ranked_first():
    from app.services.chat.reranker import rerank

    hits = [
        _Hit("The parking garage on level three closes at nine in the evening."),
        _Hit("We agreed to hold the marketing budget flat for the next quarter."),
        _Hit("Lunch will be catered by the usual vendor on Thursday."),
    ]
    out = rerank("what was decided about the budget?", hits)

    assert out[0].content.startswith("We agreed to hold the marketing budget")
    assert all(math.isfinite(h.score) for h in out)
    assert out[0].score > out[1].score


def test_a_passage_longer_than_the_engine_bound_is_scored_not_refused():
    from app.services.chat.reranker import rerank

    long_tail = " filler" * 600  # about 4,200 code points: past the 2,000 bound
    hits = [
        _Hit("Nothing about money here." + long_tail),
        _Hit("The budget decision was to hold spending flat." + long_tail),
    ]
    out = rerank("what was decided about the budget?", hits)

    assert out is not hits, "the engine refused the call and the pool kept retrieval order"
    assert out[0].content.startswith("The budget decision")
