"""An embedding-provider outage degrades search to BM25, never to a 500 (#1232, plan 2.3).

With an app-side provider the query vector is computed in the API before the request reaches
OpenSearch. A timeout there must leave a keyword-only body (no ``hybrid`` wrapper, so no fusion
pipeline is attached to a one-leg query), count the fallback, and raise nothing.
"""

from __future__ import annotations

from collections.abc import Iterator
from collections.abc import Sequence
from unittest.mock import patch

import pytest

from app.services.embeddings.types import EmbeddingProviderError
from app.services.embeddings.types import EmbeddingSpec
from app.services.embeddings.types import ProviderHealth
from app.services.search import chunk_retrieval
from app.services.search import semantic_clause
from app.services.search.hybrid_search_service import HybridSearchService
from tests.fixtures.space_handles import original_space

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("semantic_query_cache")]

_SPEC = EmbeddingSpec(
    model="sentence-transformers/all-MiniLM-L6-v2",
    revision=None,
    dimension=3,
    window_tokens=128,
    space_type="cosinesimil",
    provider="remote",
)


class _Provider:
    server_side = False
    spec = _SPEC

    def __init__(self, *, fail: bool) -> None:
        self.fail = fail
        self.calls = 0

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self.embed_query(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        self.calls += 1
        if self.fail:
            raise EmbeddingProviderError("read timed out after 1.5s", reason="timeout")
        return [0.1, 0.2, 0.3]

    def health(self) -> ProviderHealth:
        return ProviderHealth(ok=not self.fail, detail="fake")


@pytest.fixture(autouse=True)
def _fresh_query_cache() -> Iterator[None]:
    semantic_clause.clear_query_vector_cache()
    yield
    semantic_clause.clear_query_vector_cache()


def test_timeout_yields_no_clause_and_counts_the_fallback() -> None:
    with patch.object(semantic_clause.telemetry, "count_semantic_fallback") as counted:
        clause = semantic_clause.semantic_clause(
            "pricing decision", 50, space=original_space(_Provider(fail=True)), model_id="m"
        )

    assert clause is None
    counted.assert_called_once_with("timeout")


def test_app_provider_builds_a_knn_clause_from_its_vector() -> None:
    clause = semantic_clause.semantic_clause(
        "pricing decision", 50, space=original_space(_Provider(fail=False)), model_id=None
    )

    assert clause == {"knn": {"embedding": {"vector": [0.1, 0.2, 0.3], "k": 50}}}


def test_app_provider_nests_the_filters_inside_the_knn_clause() -> None:
    acl = [{"term": {"accessible_user_ids": 7}}]
    clause = semantic_clause.semantic_clause(
        "pricing decision",
        50,
        space=original_space(_Provider(fail=False)),
        model_id=None,
        filters=acl,
    )

    assert clause is not None
    assert clause["knn"]["embedding"]["filter"] == {"bool": {"filter": acl}}


def test_query_vectors_are_cached_per_text() -> None:
    provider = _Provider(fail=False)
    space = original_space(provider)
    semantic_clause.semantic_clause("pricing decision", 50, space=space, model_id=None)
    semantic_clause.semantic_clause("pricing decision", 10, space=space, model_id=None)
    semantic_clause.semantic_clause("budget", 10, space=space, model_id=None)

    assert provider.calls == 2


def test_a_failure_is_not_cached() -> None:
    provider = _Provider(fail=True)
    space = original_space(provider)
    assert semantic_clause.semantic_clause("q", 5, space=space, model_id=None) is None
    provider.fail = False
    assert semantic_clause.semantic_clause("q", 5, space=space, model_id=None) is not None

    assert provider.calls == 2


def test_chat_body_falls_back_to_bm25_only() -> None:
    service = HybridSearchService()
    filters = [{"term": {"user_id": 1}}]
    body = chunk_retrieval._build_body(
        "pricing decision",
        filters,
        10,
        True,
        "m",
        service,
        "hybrid",
        space=original_space(_Provider(fail=True)),
    )

    assert "hybrid" not in body["query"]
    assert body["query"]["bool"]["filter"] == filters
    assert "knn" not in str(body)


def test_search_decision_degrades_without_raising() -> None:
    service = HybridSearchService()
    space = original_space(_Provider(fail=True))
    with patch.object(semantic_clause, "semantic_search_enabled", return_value=True):
        decision = service._generate_query_embedding("pricing decision", "hybrid", space)
        fell_back = service._semantic_provider_failed(decision[0], decision[2], "hybrid", space)

    assert decision == (None, False, False)
    assert fell_back is True


def test_healthy_provider_is_not_flagged() -> None:
    service = HybridSearchService()
    space = original_space(_Provider(fail=False))
    with patch.object(semantic_clause, "semantic_search_enabled", return_value=True):
        vector, use_hybrid, use_neural = service._generate_query_embedding("q", "hybrid", space)
        fell_back = service._semantic_provider_failed(vector, use_neural, "hybrid", space)

    assert (vector, use_hybrid, use_neural) == ([0.1, 0.2, 0.3], True, True)
    assert fell_back is False


def test_a_space_whose_model_failed_its_check_is_never_queried() -> None:
    provider = _Provider(fail=False)
    space = original_space(provider, mismatch="not_served")
    service = HybridSearchService()

    clause = semantic_clause.semantic_clause("pricing", 50, space=space, model_id=None)
    with patch.object(semantic_clause, "semantic_search_enabled", return_value=True):
        decision = service._generate_query_embedding("pricing", "hybrid", space)
        flagged = service._semantic_provider_failed(decision[0], decision[2], "hybrid", space)

    assert clause is None
    assert decision == (None, False, False) and flagged is True
    assert provider.calls == 0, "a mismatched space must not be embedded with any model"


def test_two_spaces_never_share_a_cached_query_vector() -> None:
    first, second = _Provider(fail=False), _Provider(fail=False)

    semantic_clause.semantic_clause("pricing", 5, space=original_space(first), model_id=None)
    semantic_clause.semantic_clause("pricing", 5, space=original_space(second), model_id=None)

    assert (first.calls, second.calls) == (1, 1)
