"""Contract of a ``remote`` embedding server, against a REAL one (#1232, plan 2.9).

Parameterised by URL so the same contract runs against text-embeddings-inference in the wave
and later against any other server that claims the OpenAI-compatible ``/v1/embeddings`` shape.
Opt-in (``opt_in_gate``): it needs a running server, which the default stack does not start.
Run it with ``SEARCH_EMBEDDING_CONTRACT_URLS=http://localhost:<port>`` and
``-m 'integration and opt_in_gate'``. Reference: TEI OpenAPI 1.10.1,
https://huggingface.github.io/text-embeddings-inference/openapi.json
"""

from __future__ import annotations

import math
import os
from concurrent.futures import ThreadPoolExecutor

import pytest
import requests

from app.services.embeddings.factory import spec_for
from app.services.embeddings.remote_adapter import RemoteEmbeddingProvider
from app.services.embeddings.remote_adapter import parse_urls

pytestmark = [pytest.mark.integration, pytest.mark.opt_in_gate]

_MODEL = "huggingface/sentence-transformers/all-MiniLM-L6-v2"
_URLS = parse_urls(os.environ.get("SEARCH_EMBEDDING_CONTRACT_URLS", ""))


@pytest.fixture(params=_URLS or ["<unset>"])
def url(request: pytest.FixtureRequest) -> str:
    if request.param == "<unset>":
        pytest.fail("set SEARCH_EMBEDDING_CONTRACT_URLS to the server(s) under test")
    return str(request.param)


def test_info_names_the_model_and_its_limits(url: str) -> None:
    info = requests.get(f"{url}/info", timeout=5).json()

    assert info["model_id"] == "sentence-transformers/all-MiniLM-L6-v2"
    assert info["model_dtype"] == "float32"
    assert info["max_client_batch_size"] >= 1
    assert info["max_input_length"] >= 128


def test_vectors_are_deterministic_and_of_the_spec_dimension(url: str) -> None:
    provider = RemoteEmbeddingProvider(spec_for(_MODEL, "remote"), [url])
    text = "The team agreed to ship the pricing update next week."

    first, second = provider.embed_documents([text, text])
    again = provider.embed_query(text)

    assert len(first) == 384
    assert first == second
    cosine = sum(a * b for a, b in zip(first, again, strict=True)) / (
        math.sqrt(sum(a * a for a in first)) * math.sqrt(sum(b * b for b in again))
    )
    assert cosine > 0.99999


def test_a_batch_over_the_server_limit_is_split_not_refused(url: str) -> None:
    provider = RemoteEmbeddingProvider(spec_for(_MODEL, "remote"), [url])
    texts = [f"sentence number {i} about the budget review" for i in range(100)]

    vectors = provider.embed_documents(texts)

    assert len(vectors) == 100


def test_overload_answers_429_rather_than_hanging(url: str) -> None:
    body = {"input": ["load " * 200] * 32, "model": "sentence-transformers/all-MiniLM-L6-v2"}

    def _one(_: int) -> int:
        return requests.post(f"{url}/v1/embeddings", json=body, timeout=60).status_code

    with ThreadPoolExecutor(max_workers=128) as pool:
        codes = list(pool.map(_one, range(512)))

    assert set(codes) <= {200, 429}
    assert 429 in codes
