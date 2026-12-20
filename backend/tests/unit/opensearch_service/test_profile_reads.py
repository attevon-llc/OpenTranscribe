"""Profile vector reads: addressed by id, bounded, and an outage is never an empty answer."""

from __future__ import annotations

import pytest
from opensearchpy.exceptions import ConnectionError as OpenSearchConnectionError

from app.services.opensearch_service import client as client_module
from app.services.opensearch_service import profile_reads as reads
from app.services.opensearch_service.client import OpenSearchUnavailableError

pytestmark = pytest.mark.unit


class _Cluster:
    def __init__(self, docs=None, error=None):
        self.docs, self.error, self.bodies = docs or [], error, []

    def mget(self, body):
        self.bodies.append(body)
        if self.error:
            raise self.error
        return {"docs": self.docs}


@pytest.fixture
def cluster(monkeypatch):
    c = _Cluster()
    monkeypatch.setattr(client_module, "opensearch_client", c)
    return c


def test_only_profiles_with_a_stored_vector_are_returned(cluster):
    cluster.docs = [
        {"_id": "profile_a", "found": True, "_source": {"embedding": [0.1, 0.2]}},
        {"_id": "profile_b", "found": False},
        {"_id": "profile_c", "found": True, "_source": {}},
    ]

    assert reads.get_profile_embeddings_batch(["a", "b", "c"]) == {"a": [0.1, 0.2]}


def test_the_read_names_documents_by_id_and_asks_for_the_vector_only(cluster):
    reads.get_profile_embeddings_batch(["a", "b"])

    docs = cluster.bodies[0]["docs"]
    assert [d["_id"] for d in docs] == ["profile_a", "profile_b"]
    assert all(d["_source"] == ["embedding"] for d in docs)


def test_no_ids_means_no_call(cluster):
    assert reads.get_profile_embeddings_batch([]) == {}
    assert cluster.bodies == []


def test_more_than_the_batch_bound_is_refused_before_any_call(cluster):
    with pytest.raises(ValueError, match="at most"):
        reads.get_profile_embeddings_batch([str(i) for i in range(reads.MGET_BATCH + 1)])

    assert cluster.bodies == []


def test_exactly_the_bound_is_one_call(cluster):
    reads.get_profile_embeddings_batch([str(i) for i in range(reads.MGET_BATCH)])

    assert len(cluster.bodies) == 1


def test_a_cluster_error_is_unavailable_not_empty(cluster):
    cluster.error = OpenSearchConnectionError("N/A", "refused", None)

    with pytest.raises(OpenSearchUnavailableError):
        reads.get_profile_embeddings_batch(["a"])


def test_no_client_with_opensearch_on_is_unavailable(monkeypatch):
    monkeypatch.setattr(client_module, "opensearch_client", None)
    monkeypatch.setattr(reads.settings, "OPENSEARCH_ENABLED", True, raising=False)

    with pytest.raises(OpenSearchUnavailableError):
        reads.get_profile_embeddings_batch(["a"])


def test_no_client_with_opensearch_off_is_an_honest_empty_answer(monkeypatch):
    monkeypatch.setattr(client_module, "opensearch_client", None)
    monkeypatch.setattr(reads.settings, "OPENSEARCH_ENABLED", False, raising=False)

    assert reads.get_profile_embeddings_batch(["a"]) == {}
