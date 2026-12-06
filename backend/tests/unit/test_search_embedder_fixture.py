"""The helper that seeds hybrid integration indexes tells "no engine" from "engine ready".

The four hybrid integration modules used to skip when ``OPENSEARCH_TEST_MODEL_ID`` was unset, and
on an engine-backed stack nothing sets it. They now embed through the app's own provider; these
checks prove the helper reports why it cannot (so a hybrid test fails with the reason instead of
skipping) and writes vectors exactly as the production write path does.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest

from app.services.embeddings.types import EmbeddingProviderError
from app.services.embeddings.types import EmbeddingSpec
from app.services.embeddings.types import ProviderHealth
from tests.fixtures import search_embedder

pytestmark = pytest.mark.unit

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

    def __init__(self, *, fail: bool = False, width: int = 3) -> None:
        self._fail = fail
        self._width = width
        self.calls: list[list[str]] = []

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if self._fail:
            raise EmbeddingProviderError("connection refused", reason="unreachable")
        self.calls.append(list(texts))
        return [[float(len(t))] * self._width for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return [float(len(text))] * self._width

    def health(self) -> ProviderHealth:
        return ProviderHealth(ok=True, detail="")


def _use(monkeypatch: pytest.MonkeyPatch, provider: object) -> None:
    monkeypatch.setattr(search_embedder.factory, "get_embedding_provider", lambda: provider)


def test_a_working_engine_provider_is_returned_with_no_reason(monkeypatch):
    provider = _Provider()
    _use(monkeypatch, provider)

    assert search_embedder.probe_app_embedder() == (provider, "")
    assert provider.calls == [["probe"]]


def test_a_server_side_provider_is_reported_not_used(monkeypatch):
    provider = _Provider()
    provider.server_side = True
    _use(monkeypatch, provider)

    found, reason = search_embedder.probe_app_embedder()

    assert found is None
    assert "SEARCH_EMBEDDING_PROVIDER" in reason and provider.calls == []


def test_an_engine_that_does_not_answer_is_reported_with_its_reason(monkeypatch):
    _use(monkeypatch, _Provider(fail=True))

    found, reason = search_embedder.probe_app_embedder()

    assert found is None
    assert "unreachable" in reason and "engine" in reason


def test_a_vector_of_the_wrong_width_is_reported(monkeypatch):
    _use(monkeypatch, _Provider(width=5))

    found, reason = search_embedder.probe_app_embedder()

    assert found is None
    assert "width 5" in reason and "3" in reason


def test_a_hybrid_test_fails_loudly_without_an_embedder():
    with pytest.raises(AssertionError, match="needs the engine's embeddings: the engine is down"):
        search_embedder.require_embedder((None, "the engine is down"))


def test_a_hybrid_test_gets_the_provider_when_there_is_one():
    provider = _Provider()

    assert search_embedder.require_embedder((provider, "")) is provider


def test_vectors_are_written_from_embedding_text_in_order_and_in_bounded_batches(monkeypatch):
    provider = _Provider()
    monkeypatch.setattr(search_embedder, "_SEED_BATCH", 2)
    documents: list[dict[str, Any]] = [
        {"embedding_text": "aa", "content": "ignored"},
        {"content": "bbb"},
        {"embedding_text": "c"},
    ]

    search_embedder.embed_in_place(provider, documents)

    assert [d["embedding"] for d in documents] == [[2.0] * 3, [3.0] * 3, [1.0] * 3]
    assert provider.calls == [["aa", "bbb"], ["c"]]
