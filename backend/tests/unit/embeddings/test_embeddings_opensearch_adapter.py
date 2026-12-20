"""The ML Commons embedding adapter: the predict request shape and every failure mapped to a reason."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from opensearchpy.exceptions import ConnectionError as OpenSearchConnectionError
from sqlalchemy.exc import SQLAlchemyError

from app.core.exceptions import ServiceUnavailableError
from app.services.embeddings import opensearch_adapter as adapter
from app.services.embeddings.types import EmbeddingProviderError
from app.services.opensearch_service import client as client_module
from app.services.search import ml_model_service

pytestmark = pytest.mark.unit


def _result(*vectors):
    return {
        "inference_results": [
            {"output": [{"name": "sentence_embedding", "data": v}]} for v in vectors
        ]
    }


class _Transport:
    def __init__(self, response=None, error=None):
        self.response, self.error, self.requests = response, error, []

    def perform_request(self, method, url, body=None):
        self.requests.append((method, url, body))
        if self.error:
            raise self.error
        return self.response


@pytest.fixture
def env(monkeypatch):
    e = SimpleNamespace(
        model_id="model-1", transport=_Transport(_result([1, 2], [3, 4])), errors=[]
    )
    service = SimpleNamespace(get_active_model_id=lambda: e.model_id)
    monkeypatch.setattr(ml_model_service, "get_ml_model_service", lambda: service)
    monkeypatch.setattr(
        client_module, "opensearch_client", SimpleNamespace(transport=e.transport), raising=False
    )
    import app.services.opensearch_service as pkg

    monkeypatch.setattr(pkg, "get_opensearch_client", lambda: client_module.opensearch_client)
    monkeypatch.setattr(adapter.telemetry, "count_embedding_error", lambda p, r: e.errors.append(r))
    monkeypatch.setattr(adapter.telemetry, "observe_embedding", lambda *a, **k: None)
    return e


def test_documents_go_to_the_active_models_predict_endpoint(env):
    vectors = adapter.OpenSearchEmbeddingProvider().embed_documents(["a", "b"])

    assert vectors == [[1.0, 2.0], [3.0, 4.0]]
    method, url, body = env.transport.requests[0]
    assert (method, url) == ("POST", "/_plugins/_ml/models/model-1/_predict")
    assert body == {
        "text_docs": ["a", "b"],
        "return_number": True,
        "target_response": ["sentence_embedding"],
    }


def test_no_texts_means_no_request(env):
    assert adapter.OpenSearchEmbeddingProvider().embed_documents([]) == []
    assert env.transport.requests == []


def test_a_query_is_the_first_vector_of_a_one_text_call(env):
    env.transport.response = _result([9, 8])

    assert adapter.OpenSearchEmbeddingProvider().embed_query("q") == [9.0, 8.0]


def test_no_active_model_is_reported_as_no_model(env):
    env.model_id = None

    with pytest.raises(EmbeddingProviderError) as caught:
        adapter.OpenSearchEmbeddingProvider().embed_documents(["a"])

    assert caught.value.reason == "no_model" and env.errors == ["no_model"]
    assert env.transport.requests == []


def test_a_cluster_error_is_a_request_failure_naming_only_the_type(env):
    env.transport.error = OpenSearchConnectionError("N/A", "10.0.0.5 refused", None)

    with pytest.raises(EmbeddingProviderError) as caught:
        adapter.OpenSearchEmbeddingProvider().embed_documents(["a"])

    assert caught.value.reason == "request" and env.errors == ["request"]
    assert "10.0.0.5" not in str(caught.value)


def test_a_vector_count_mismatch_is_a_bad_response(env):
    env.transport.response = _result([1, 2])

    with pytest.raises(EmbeddingProviderError) as caught:
        adapter.OpenSearchEmbeddingProvider().embed_documents(["a", "b"])

    assert caught.value.reason == "bad_response" and "1 vectors for 2 texts" in str(caught.value)


def test_parse_skips_results_without_a_vector_and_keeps_order():
    response = {
        "inference_results": [
            {"output": [{"data": []}, {"data": [1, 2]}]},
            {"output": [{"data": None}]},
            {"output": None},
            {"output": [{"data": [3]}]},
        ]
    }

    assert adapter._parse_predict(response) == [[1.0, 2.0], [3.0]]
    assert adapter._parse_predict({}) == []


def test_health_is_ok_with_an_active_model(env):
    health = adapter.OpenSearchEmbeddingProvider().health()

    assert health.ok is True and "model-1" in health.detail


def test_health_reports_no_model(env):
    env.model_id = None

    health = adapter.OpenSearchEmbeddingProvider().health()

    assert health.ok is False and health.detail == "no active ML Commons model"


@pytest.mark.parametrize("error", [ServiceUnavailableError("down"), SQLAlchemyError("db")])
def test_health_turns_a_lookup_failure_into_a_verdict(monkeypatch, error):
    def boom():
        raise error

    monkeypatch.setattr(ml_model_service, "get_ml_model_service", boom)

    health = adapter.OpenSearchEmbeddingProvider().health()

    assert health.ok is False and type(error).__name__ in health.detail


def test_the_adapter_says_vectors_are_computed_server_side():
    assert adapter.OpenSearchEmbeddingProvider.server_side is True
