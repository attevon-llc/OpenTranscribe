"""HTTP embedding via an OpenAI-compatible ``/v1/embeddings`` server (#1232).

The reference server is Hugging Face text-embeddings-inference (TEI, API 1.10.1,
https://huggingface.github.io/text-embeddings-inference/openapi.json):

* ``GET /info`` names the served ``model_id`` (and ``model_sha``, ``model_dtype``,
  ``max_input_length``, ``max_client_batch_size``). Each configured URL is asked, so which
  model lives where is never configured twice; more than one URL exists only during a switch.
* ``POST /v1/embeddings`` takes ``{"input": [...], "model": ...}`` and answers
  ``{"data": [{"embedding": [...], "index": i}, ...]}``.

Texts are cut client-side to the spec's window (``truncation.py``) because TEI truncates at
the model's own maximum, not at the 128 tokens OpenSearch embeds. Retries are urllib3's
``Retry`` on the mounted adapter (429/502/503/504, ``Retry-After`` honoured), never a
hand-written loop; POST is retried because embedding is idempotent. Query calls get no retry:
their 1.5 s budget is the interactive path's, and a failure falls back to BM25.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.exceptions import InvalidHeader
from urllib3.util import Retry

from app.core.config import settings

from . import telemetry
from .truncation import WindowTruncator
from .truncation import load_tokenizer
from .types import PROVIDER_REMOTE
from .types import EmbeddingProviderError
from .types import EmbeddingSpec
from .types import ProviderHealth

logger = logging.getLogger(__name__)

_CONNECT_TIMEOUT_S = 2.0
_DOCUMENT_READ_TIMEOUT_S = 30.0
_QUERY_READ_TIMEOUT_S = 1.5
_INFO_READ_TIMEOUT_S = 5.0
#: Upper bound on inputs per request; TEI's own ``max_client_batch_size`` lowers it.
_MAX_BATCH = 32
#: How much of a refusal's body an error message carries.
_ERROR_BODY_CHARS = 300


@dataclass(frozen=True)
class ServedModel:
    """What one URL's ``GET /info`` says it serves."""

    url: str
    model_id: str
    model_sha: str | None
    dtype: str | None
    max_client_batch_size: int


def _session(retries: int) -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=retries,
        backoff_factor=0.5,
        status_forcelist=(429, 502, 503, 504),
        allowed_methods=frozenset({"GET", "POST"}),
        respect_retry_after_header=True,
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


def _retry_after(response: requests.Response) -> float | None:
    """The response's ``Retry-After`` in seconds (both RFC 9110 forms), or None.

    Parsed by urllib3's own ``Retry.parse_retry_after``, the parser the mounted adapter uses.
    """
    value = response.headers.get("Retry-After")
    if not value:
        return None
    try:
        return Retry().parse_retry_after(value)
    except InvalidHeader:
        return None


def _body_excerpt(response: requests.Response) -> str:
    """The server's own refusal text, bounded: it names why (a model that did not load)."""
    return " ".join(response.text.split())[:_ERROR_BODY_CHARS] or response.reason or "no body"


def parse_urls(raw: str) -> list[str]:
    """``SEARCH_EMBEDDING_REMOTE_URLS`` -> base URLs without a trailing slash."""
    return [u.strip().rstrip("/") for u in raw.split(",") if u.strip()]


class RemoteEmbeddingProvider:
    """Embeds through one of the configured servers, the one whose ``/info`` names the model."""

    server_side = False

    def __init__(self, spec: EmbeddingSpec, urls: Sequence[str], api_key: str = "") -> None:
        """Initialize the RemoteEmbeddingProvider."""
        self.spec = spec
        self._urls = list(urls)
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._documents = _session(retries=3)
        self._queries = _session(retries=0)
        self._inflight = threading.BoundedSemaphore(settings.SEARCH_EMBEDDING_INFLIGHT)
        self._lock = threading.Lock()
        self._served: ServedModel | None = None
        self._truncator: WindowTruncator | None = None

    def served_models(self) -> list[ServedModel]:
        """Ask every configured URL what it serves (unreachable URLs are left out)."""
        served: list[ServedModel] = []
        for url in self._urls:
            try:
                response = self._documents.get(
                    f"{url}/info",
                    headers=self._headers,
                    timeout=(_CONNECT_TIMEOUT_S, _INFO_READ_TIMEOUT_S),
                )
                response.raise_for_status()
                info: dict[str, Any] = response.json()
            except (requests.RequestException, ValueError):
                logger.warning("Embedding server %s did not answer GET /info", url, exc_info=True)
                continue
            served.append(
                ServedModel(
                    url=url,
                    model_id=str(info.get("model_id") or ""),
                    model_sha=info.get("model_sha"),
                    dtype=info.get("model_dtype"),
                    max_client_batch_size=int(info.get("max_client_batch_size") or _MAX_BATCH),
                )
            )
        return served

    def _endpoint(self) -> tuple[ServedModel, WindowTruncator]:
        with self._lock:
            if self._served is not None and self._truncator is not None:
                return self._served, self._truncator
            served = self.served_models()
            if not served:
                # No URL answered at all: the server is unreachable from here, which says
                # nothing about which model it serves (D-044). `_embed` counts it, as it
                # counts a refused POST.
                raise EmbeddingProviderError(
                    f"No configured embedding server answered GET /info for {self.spec.model}",
                    reason="connection",
                )
            match = next((s for s in served if s.model_id == self.spec.model), None)
            if match is None:
                telemetry.count_embedding_error(PROVIDER_REMOTE, "model_not_served")
                raise EmbeddingProviderError(
                    f"No configured embedding server serves {self.spec.model}",
                    reason="model_not_served",
                )
            try:
                tokenizer = load_tokenizer(self.spec.model, self.spec.revision or match.model_sha)
            except Exception as exc:  # any load failure is one provider error
                telemetry.count_embedding_error(PROVIDER_REMOTE, "tokenizer")
                raise EmbeddingProviderError(
                    f"Could not load the {self.spec.model} tokenizer ({type(exc).__name__})",
                    reason="tokenizer",
                ) from exc
            self._served = match
            self._truncator = WindowTruncator(tokenizer, self.spec.window_tokens)
            return match, self._truncator

    def _post(
        self, served: ServedModel, inputs: list[str], *, session: requests.Session, read: float
    ) -> list[list[float]]:
        try:
            response = session.post(
                f"{served.url}/v1/embeddings",
                json={"input": inputs, "model": served.model_id},
                headers=self._headers,
                timeout=(_CONNECT_TIMEOUT_S, read),
            )
        except requests.Timeout as exc:
            raise EmbeddingProviderError("Embedding request timed out", reason="timeout") from exc
        except requests.RequestException as exc:
            raise EmbeddingProviderError(
                f"Embedding request failed ({type(exc).__name__})", reason="connection"
            ) from exc
        if response.status_code != 200:
            raise EmbeddingProviderError(
                f"Embedding server answered {response.status_code}: {_body_excerpt(response)}",
                reason=f"http_{response.status_code}",
                retry_after_s=_retry_after(response),
            )
        try:
            data = sorted(response.json()["data"], key=lambda item: item["index"])
            vectors = [[float(x) for x in item["embedding"]] for item in data]
        except (ValueError, KeyError, TypeError) as exc:
            raise EmbeddingProviderError(
                "Embedding server returned an unreadable body", reason="bad_response"
            ) from exc
        if len(vectors) != len(inputs) or any(len(v) != self.spec.dimension for v in vectors):
            raise EmbeddingProviderError(
                f"Embedding server returned {len(vectors)} vectors for {len(inputs)} inputs "
                f"(expected {self.spec.dimension}d)",
                reason="bad_response",
            )
        return vectors

    def _embed(self, texts: Sequence[str], kind: str) -> list[list[float]]:
        if not texts:
            return []
        started = time.perf_counter()
        try:
            served, truncator = self._endpoint()
            inputs = truncator.truncate_all(list(texts))
            if kind == "query":
                vectors = self._post(
                    served, inputs, session=self._queries, read=_QUERY_READ_TIMEOUT_S
                )
            else:
                batch = max(1, min(_MAX_BATCH, served.max_client_batch_size))
                vectors = []
                with self._inflight:
                    for start in range(0, len(inputs), batch):
                        vectors += self._post(
                            served,
                            inputs[start : start + batch],
                            session=self._documents,
                            read=_DOCUMENT_READ_TIMEOUT_S,
                        )
        except EmbeddingProviderError as exc:
            if exc.reason != "model_not_served" and exc.reason != "tokenizer":
                telemetry.count_embedding_error(PROVIDER_REMOTE, exc.reason)
            raise
        telemetry.observe_embedding(PROVIDER_REMOTE, kind, time.perf_counter() - started)
        return vectors

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed a batch (split into server-sized requests, bounded in-flight)."""
        return self._embed(texts, "document")

    def embed_query(self, text: str) -> list[float]:
        """Embed one query on the interactive budget."""
        return self._embed([text], "query")[0]

    def health(self) -> ProviderHealth:
        """Healthy when a configured URL serves the spec's model."""
        try:
            served, _ = self._endpoint()
        except EmbeddingProviderError as exc:
            return ProviderHealth(ok=False, detail=f"unavailable ({exc.reason})")
        return ProviderHealth(
            ok=True, detail=f"{served.model_id} at {served.url} (dtype={served.dtype})"
        )
