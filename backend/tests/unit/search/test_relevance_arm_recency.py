"""SQ-R arm 2: a Gaussian recency decay on ``upload_time`` in the BM25 leg only (#1076).

Docs: https://docs.opensearch.org/latest/query-dsl/compound/function-score/ (decay functions:
``origin`` defaults to ``now`` on a date field, ``scale`` takes a unit, ``decay`` is the score at
``scale`` from the origin, and a missing field scores 1). The arm ships off (owner question Q11),
so the first tests pin that the default body carries no ``function_score`` at all.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock

import pytest

from app.core.config import Settings
from app.core.config import settings
from app.services.search import collapse_bodies
from app.services.search.collapse_bodies import _build_collapsed_bm25_body
from app.services.search.hybrid_highlight import hybrid_text_leg
from app.services.search.hybrid_search_service import HybridSearchService
from app.services.search.relevance_arms import recency_decayed
from tests.fixtures.space_handles import ServerSideProvider
from tests.fixtures.space_handles import original_space

pytestmark = pytest.mark.unit

_FILTERS: list[dict[str, Any]] = [{"term": {"x": 1}}]


@pytest.fixture
def recency_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "SEARCH_RECENCY_ENABLED", True)


@pytest.fixture
def hybrid_body(monkeypatch: pytest.MonkeyPatch) -> Callable[[], dict[str, Any]]:
    """Builds the fused body with the cluster-facing lookups stubbed out."""
    monkeypatch.setattr(HybridSearchService, "_field_options", lambda self, filters, space: None)
    monkeypatch.setattr(HybridSearchService, "_bm25_leg_is_starved", lambda self, *a, **k: False)
    monkeypatch.setattr(HybridSearchService, "_model_id_for", lambda self, space: "model")

    def build() -> dict[str, Any]:
        body, _ = collapse_bodies._build_collapsed_search_body(
            HybridSearchService(),
            "budget",
            _FILTERS,
            1,
            20,
            False,
            True,
            space=original_space(ServerSideProvider()),
        )
        return body

    return build


def test_off_by_default_no_function_score_anywhere(
    hybrid_body: Callable[[], dict[str, Any]],
) -> None:
    assert "function_score" not in json.dumps(
        _build_collapsed_bm25_body("budget", [], 1, 20, False)
    )
    assert "function_score" not in json.dumps(hybrid_body())


def test_on_wraps_the_bm25_body_text_clause_inside_must(recency_on: None) -> None:
    body = _build_collapsed_bm25_body("budget", _FILTERS, 1, 20, False)
    must = body["query"]["bool"]["must"]
    assert len(must) == 1
    scored = must[0]["function_score"]
    assert scored["boost_mode"] == "multiply"
    assert scored["functions"] == [
        {"gauss": {"upload_time": {"origin": "now", "scale": "180d", "decay": 0.5}}}
    ]
    assert "bool" in scored["query"]
    assert body["query"]["bool"]["filter"] == _FILTERS


def test_scale_and_decay_follow_their_knobs(
    recency_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "SEARCH_RECENCY_SCALE_DAYS", 30)
    monkeypatch.setattr(settings, "SEARCH_RECENCY_DECAY", 0.25)
    body = _build_collapsed_bm25_body("budget", [], 1, 20, False)
    gauss = body["query"]["bool"]["must"][0]["function_score"]["functions"][0]["gauss"]
    assert gauss == {"upload_time": {"origin": "now", "scale": "30d", "decay": 0.25}}


def test_on_decays_only_the_bm25_leg_of_the_hybrid_body(
    recency_on: None, hybrid_body: Callable[[], dict[str, Any]]
) -> None:
    legs = hybrid_body()["query"]["hybrid"]["queries"]
    assert "function_score" in json.dumps(legs[0])
    assert "function_score" not in json.dumps(legs[1])


def test_the_hybrid_text_leg_stays_a_bool_the_highlight_pass_can_reuse(
    recency_on: None, hybrid_body: Callable[[], dict[str, Any]]
) -> None:
    leg = hybrid_text_leg(hybrid_body())
    assert leg is not None
    assert set(leg) == {"must", "filter"}
    assert "function_score" in leg["must"][0]


def test_a_browse_with_no_query_is_never_decayed(recency_on: None) -> None:
    body = _build_collapsed_bm25_body("", [], 1, 20, False)
    assert body["query"]["bool"]["must"] == [{"match_all": {}}]


def test_the_starvation_count_is_unaffected_by_the_arm(
    recency_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = MagicMock()
    client.count.return_value = {"count": 0}
    monkeypatch.setattr(HybridSearchService, "_client", staticmethod(lambda: client))
    clause = recency_decayed({"match": {"content": "x"}})
    assert HybridSearchService()._bm25_leg_is_starved(clause, [], original_space()) is True


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("SEARCH_RECENCY_SCALE_DAYS", 0),
        ("SEARCH_RECENCY_DECAY", 0),
        ("SEARCH_RECENCY_DECAY", 1),
    ],
)
def test_an_unusable_decay_setting_is_refused(name: str, value: float) -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match=name):
        Settings(**{name: value})
