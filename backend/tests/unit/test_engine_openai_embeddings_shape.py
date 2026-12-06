"""The engine's OpenAI-compatible embeddings, as the ``remote`` provider reads them (RF-T1).

The engine test ``engine/crates/ot-engine-server/tests/text_server.rs``
(``openai_embeddings_match_the_backend_provider_fixtures``) sends ``embeddings_request.json`` to
a real in-process engine and requires its reply and ``GET /info`` to equal
``embeddings_reply.json`` and ``info_reply.json``. This test runs the provider's own
``embed_documents`` over a ``requests`` transport adapter that answers with those files: the
request body it sends must be the fixture request, and the vectors it returns must be the
fixture reply's. Together the two tests pin the wire shape from both ends with no server.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import requests
from requests.adapters import BaseAdapter
from tokenizers import Tokenizer

from app.services.embeddings import remote_adapter
from app.services.embeddings.remote_adapter import RemoteEmbeddingProvider
from app.services.embeddings.types import EmbeddingSpec

pytestmark = pytest.mark.unit

_ENGINE = Path(__file__).resolve().parents[3] / "engine" / "crates"
_FIXTURES = _ENGINE / "ot-engine-server" / "tests" / "fixtures" / "openai"
# The all-MiniLM-L6-v2 tokenizer the engine's tokenizer parity test uses.
_TOKENIZER = _ENGINE / "ot-engine-text" / "tests" / "fixtures" / "tokenizer" / "tokenizer.json"
_URL = "http://ot-engine:8710"


def _fixture(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((_FIXTURES / name).read_text())
    return data


class _EngineFixtures(BaseAdapter):
    """Answers ``GET /info`` and ``POST /v1/embeddings`` with the engine's fixture replies."""

    def __init__(self) -> None:
        super().__init__()
        self.posted: list[Any] = []

    def send(
        self,
        request: requests.PreparedRequest,
        stream: bool = False,
        timeout: float | tuple[float | None, float | None] | None = None,
        verify: bool | str = True,
        cert: str | tuple[str, str] | None = None,
        proxies: dict[str, str] | None = None,
    ) -> requests.Response:
        """Answer from the fixtures; record each POST body as JSON."""
        if request.method == "POST":
            assert request.url == f"{_URL}/v1/embeddings"
            assert isinstance(request.body, bytes | str)
            self.posted.append(json.loads(request.body))
            body = _fixture("embeddings_reply.json")
        else:
            assert request.url == f"{_URL}/info"
            body = _fixture("info_reply.json")
        response = requests.Response()
        response.status_code = 200
        response.url = request.url or ""
        response.request = request
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps(body).encode()
        return response

    def close(self) -> None:
        """Nothing to release."""


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> tuple[RemoteEmbeddingProvider, _EngineFixtures]:
    monkeypatch.setattr(
        remote_adapter, "load_tokenizer", lambda *_: Tokenizer.from_file(str(_TOKENIZER))
    )
    info = _fixture("info_reply.json")
    spec = EmbeddingSpec(
        model=info["model_id"],
        revision=info["model_sha"],
        dimension=4,
        window_tokens=128,
        space_type="cosinesimil",
        provider="remote",
    )
    instance = RemoteEmbeddingProvider(spec, [_URL])
    adapter = _EngineFixtures()
    instance._documents.mount("http://", adapter)
    return instance, adapter


def test_provider_embeds_through_the_engine_shapes(
    provider: tuple[RemoteEmbeddingProvider, _EngineFixtures],
) -> None:
    remote, adapter = provider
    request = _fixture("embeddings_request.json")

    vectors = remote.embed_documents(request["input"])

    assert adapter.posted == [request]
    assert vectors == [item["embedding"] for item in _fixture("embeddings_reply.json")["data"]]


def test_provider_health_names_the_engine_model(
    provider: tuple[RemoteEmbeddingProvider, _EngineFixtures],
) -> None:
    remote, _ = provider

    health = remote.health()

    assert health.ok
    assert _fixture("info_reply.json")["model_id"] in health.detail
