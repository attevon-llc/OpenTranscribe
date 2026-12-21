"""The search quality corpus fails at once, naming the cause, when it cannot embed (D-044).

The corpus is indexed in the test process, so it embeds through whatever engine address that
process has. On the release shards it had none it could resolve, and every file parked
"waiting" until the fixture's indexing wait reported "no chunks". The fixture now asks the
provider first; these cases drive the real adapter against a closed port and a fake engine.
"""

from __future__ import annotations

import socket

import pytest

from app.services.embeddings import factory
from app.services.embeddings.remote_adapter import RemoteEmbeddingProvider
from app.services.embeddings.types import EmbeddingSpec
from tests.fixtures.fake_embedding_http import FakeEmbeddingServer
from tests.fixtures.fake_embedding_http import serve_embeddings
from tests.fixtures.search_corpus_stack import assert_app_embedder_usable

pytestmark = pytest.mark.unit

_SPEC = EmbeddingSpec(
    model="sentence-transformers/all-MiniLM-L6-v2",
    revision=None,
    dimension=3,
    window_tokens=128,
    space_type="cosinesimil",
    provider="remote",
)


def _closed_url() -> str:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return f"http://127.0.0.1:{port}"


def _configure(monkeypatch: pytest.MonkeyPatch, urls: list[str]) -> None:
    monkeypatch.setattr(factory.settings, "SEARCH_EMBEDDING_PROVIDER", "remote")
    provider = RemoteEmbeddingProvider(_SPEC, urls)
    monkeypatch.setattr(factory, "configured_provider", lambda: provider)


def test_an_engine_this_process_cannot_reach_fails_at_once_and_says_so(monkeypatch):
    _configure(monkeypatch, [_closed_url()])

    with pytest.raises(pytest.fail.Exception) as failed:
        assert_app_embedder_usable()

    message = str(failed.value)
    assert "not usable from this test process" in message
    assert "unavailable (connection)" in message
    assert "ENGINE_ENV" in message


def test_an_engine_that_serves_another_model_fails_as_not_served(monkeypatch):
    with serve_embeddings(FakeEmbeddingServer("another/model", 3)) as server:
        _configure(monkeypatch, [server.url])
        with pytest.raises(pytest.fail.Exception) as failed:
            assert_app_embedder_usable()

    assert "unavailable (model_not_served)" in str(failed.value)


def test_the_opensearch_provider_embeds_server_side_and_is_not_asked(monkeypatch):
    monkeypatch.setattr(factory.settings, "SEARCH_EMBEDDING_PROVIDER", "opensearch")

    built: list[str] = []
    monkeypatch.setattr(factory, "configured_provider", lambda: built.append("built"))

    assert_app_embedder_usable()

    assert built == [], "the configured provider must not be built under opensearch"
