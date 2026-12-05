"""The kNN leg must apply the access filter INSIDE the vector search (#1076 S2).

``bool.filter`` around a ``neural`` clause is a post-filter on the ANN result: the
engine first takes the ``k`` nearest chunks of the WHOLE index, then drops the ones
the caller may not read. When another tenant owns thousands of near-duplicates, all
``k`` slots go to chunks the caller cannot see, the filter empties the leg, and the
caller's own best matches are never returned (silent recall loss, no error).

The engine-side proof is
``tests/integration/test_semantic_recall_under_acl_filter_opensearch.py``. This unit
test pins the shape that causes it, so it runs without a cluster: every ``neural``
clause the search bodies build must carry the filter itself
(``neural.<field>.filter``, Lucene efficient filtering), not only its ``bool`` parent.

Strict xfail until S2 moves the filter into ``semantic_clause.py``; the fix flips it
to a hard pass (XPASS(strict) fails the run, forcing the marker's removal).
"""

from __future__ import annotations

from typing import Any

import pytest

from app.services.search.collapse_bodies import _build_collapsed_search_body
from app.services.search.hybrid_search_service import HybridSearchService

pytestmark = [pytest.mark.unit]

_KNOWN_BUG = pytest.mark.xfail(
    strict=True,
    reason="#1076 S2: the ACL filter wraps the neural clause as a post-filter on the "
    "top-k kNN window instead of sitting inside it",
)

USER_ID = 1076


def _neural_clauses(node: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "neural":
                found.append(value)
            else:
                found.extend(_neural_clauses(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(_neural_clauses(item))
    return found


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch) -> HybridSearchService:
    svc = HybridSearchService()
    monkeypatch.setattr(HybridSearchService, "_get_neural_model_id", lambda self: "model-1076")
    return svc


def _body(svc: HybridSearchService, *, starved: bool, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        HybridSearchService, "_bm25_leg_is_starved", lambda self, clause, filters: starved
    )
    filters = svc._build_filters(USER_ID, None, None, None, None)
    body, _ = _build_collapsed_search_body(
        svc, "a question about meaning", filters, 1, 20, False, True
    )
    return body, filters


@_KNOWN_BUG
@pytest.mark.parametrize("starved", [False, True], ids=["hybrid", "neural-only"])
def test_the_access_filter_reaches_the_neural_clause_itself(service, monkeypatch, starved):
    body, filters = _body(service, starved=starved, monkeypatch=monkeypatch)

    clauses = _neural_clauses(body)
    assert len(clauses) == 1, "expected exactly one neural clause in the body"
    assert filters, "the access filter must not be empty for this test to mean anything"
    (field_spec,) = clauses[0].values()
    assert field_spec.get("filter"), (
        "the neural clause carries no filter of its own: the access filter is applied "
        "after the top-k kNN window, so another tenant's near-duplicates can crowd the "
        "caller's matches out of it"
    )
