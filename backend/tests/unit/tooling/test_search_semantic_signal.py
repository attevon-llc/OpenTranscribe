"""The search-quality harness reads the semantic signal this architecture serves search with (D-055).

``neural_available`` (``tests/fixtures/search_corpus_stack.py``) gated the semantic search-quality
tests on a DEPLOYED ML Commons model. The default provider embeds in the engine and registers no
model, so ``GET /search/models/neural`` answers ``active_model_id=None`` with every registry row
``NOT_REGISTERED``; matching rows on ``None == None`` picked one of those and skipped five tests on
every healthy stack, which the gate's zero skip ceiling turned into NOT MEASURED.
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.fixtures.search_corpus_stack import semantic_search_problem

pytestmark = pytest.mark.unit


def _row(model_id: str | None, state: str) -> dict[str, Any]:
    """One registry row as ``get_neural_models`` builds it."""
    return {
        "model_name": "huggingface/sentence-transformers/all-MiniLM-L6-v2",
        "registered": model_id is not None,
        "deployed": state == "DEPLOYED",
        "model_id": model_id,
        "state": state,
    }


def _status(active: str | None, semantic: bool, rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "neural_enabled": True,
        "models": rows,
        "active_model_id": active,
        "active_model_name": None,
        "semantic_available": semantic,
    }


def test_the_engine_provider_shape_is_serving() -> None:
    """The payload the release run's backend gave: no ML Commons model, semantic search on."""
    rows = [_row(None, "NOT_REGISTERED"), _row(None, "NOT_REGISTERED")]
    assert semantic_search_problem(_status(None, True, rows)) is None


def test_bm25_only_is_a_problem_in_either_shape() -> None:
    engine = semantic_search_problem(_status(None, False, [_row(None, "NOT_REGISTERED")]))
    assert engine is not None and "BM25 only" in engine
    opensearch = semantic_search_problem(_status("m1", False, [_row("m1", "DEPLOYED")]))
    assert opensearch is not None and "BM25 only" in opensearch


def test_the_opensearch_provider_needs_its_active_model_deployed() -> None:
    assert semantic_search_problem(_status("m1", True, [_row("m1", "DEPLOYED")])) is None
    deploying = semantic_search_problem(_status("m1", True, [_row("m1", "DEPLOYING")]))
    assert deploying is not None and "'DEPLOYING'" in deploying
    missing = semantic_search_problem(_status("m2", True, [_row("m1", "DEPLOYED")]))
    assert missing is not None and "'m2'" in missing


def test_model_state_is_read_as_well_as_state() -> None:
    """The ML Commons API names the field ``model_state``; the endpoint's rows say ``state``."""
    row = {"model_id": "m1", "model_state": "DEPLOYED"}
    assert semantic_search_problem(_status("m1", True, [row])) is None
