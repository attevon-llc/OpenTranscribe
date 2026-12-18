"""Profile similarity search pinned against a fake cluster: score conversion, filters, failure.

``calculate_profile_similarity`` is the profile kNN read speaker matching acts on. Every test
that reaches it replaced it with a stub, so nothing pinned what it returns: the cosine
conversion of ``_score`` (``(1 + cos) / 2`` back to ``cos``), the threshold, the dropped
hits, the scope filter in the query, and the ``strict`` outage contract.
"""

from __future__ import annotations

from typing import Any

import pytest
from opensearchpy.exceptions import TransportError

from app.services.opensearch_service.client import OpenSearchUnavailableError
from app.services.speakers.profile_embedding_service import ProfileEmbeddingService


class _Indices:
    def exists(self, index: str) -> bool:
        return True


class _FakeCluster:
    """Answers the profile-existence probe, then the kNN query."""

    def __init__(self, hits: list[dict[str, Any]], *, fail_knn: bool = False) -> None:
        self.indices = _Indices()
        self.hits = hits
        self.fail_knn = fail_knn
        self.bodies: list[dict[str, Any]] = []

    def search(self, index: str, body: dict[str, Any]) -> dict[str, Any]:
        self.bodies.append(body)
        if "knn" not in body["query"]:
            return {"hits": {"total": {"value": 1}, "hits": []}}
        if self.fail_knn:
            raise TransportError(503, "search_phase_execution_exception", {})
        return {"hits": {"hits": self.hits}}


def _hit(score: float, **source: Any) -> dict[str, Any]:
    return {"_score": score, "_source": source}


@pytest.fixture
def cluster(monkeypatch):
    def install(fake: _FakeCluster | None) -> _FakeCluster | None:
        monkeypatch.setattr("app.services.opensearch_service.client.opensearch_client", fake)
        return fake

    return install


def test_returns_matches_above_the_raw_cosine_threshold(cluster):
    fake = cluster(
        _FakeCluster(
            [
                _hit(0.9, profile_id=1, profile_uuid="u-1", profile_name="Ann", speaker_count=3),
                _hit(0.85, profile_id=2, profile_uuid="u-2", profile_name="Bob"),
                _hit(0.95, profile_id=3, profile_name=None),
                _hit(0.95, profile_id=4, profile_name="Cy", updated_at="2026-01-01"),
            ]
        )
    )
    matches = ProfileEmbeddingService.calculate_profile_similarity(
        [0.1, 0.2], user_id=7, threshold=0.75
    )
    assert [m["profile_id"] for m in matches] == [1, 4]
    assert matches[0] == {
        "profile_id": 1,
        "profile_uuid": "u-1",
        "profile_name": "Ann",
        "similarity": pytest.approx(0.8),
        "embedding_count": 3,
        "last_update": None,
    }
    assert matches[1]["profile_uuid"] == "4"
    assert matches[1]["embedding_count"] == 1
    assert matches[1]["last_update"] == "2026-01-01"
    knn_filters = fake.bodies[-1]["query"]["knn"]["embedding"]["filter"]["bool"]["filter"]
    assert {"term": {"user_id": 7}} in knn_filters
    assert {"term": {"document_type": "profile"}} in knn_filters


def test_shared_scope_filters_by_profile_ids(cluster):
    fake = cluster(_FakeCluster([]))
    ProfileEmbeddingService.calculate_profile_similarity(
        [0.1], user_id=7, accessible_profile_ids={5}
    )
    knn_filters = fake.bodies[-1]["query"]["knn"]["embedding"]["filter"]["bool"]["filter"]
    assert {"terms": {"profile_id": [5]}} in knn_filters
    assert {"term": {"user_id": 7}} not in knn_filters


def test_knn_failure_is_empty_unless_strict(cluster):
    cluster(_FakeCluster([], fail_knn=True))
    assert ProfileEmbeddingService.calculate_profile_similarity([0.1], user_id=7) == []
    with pytest.raises(OpenSearchUnavailableError):
        ProfileEmbeddingService.calculate_profile_similarity([0.1], user_id=7, strict=True)


def test_no_client_is_empty_unless_strict(cluster, monkeypatch):
    cluster(None)
    monkeypatch.setattr("app.core.config.settings.OPENSEARCH_ENABLED", True)
    assert ProfileEmbeddingService.calculate_profile_similarity([0.1], user_id=7) == []
    with pytest.raises(OpenSearchUnavailableError):
        ProfileEmbeddingService.calculate_profile_similarity([0.1], user_id=7, strict=True)
