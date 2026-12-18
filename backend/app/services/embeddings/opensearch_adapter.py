"""The default provider: vectors are computed inside OpenSearch by ML Commons (#1232).

Index time attaches the ``text_embedding`` ingest pipeline (``services/search/pipelines.py``);
query time sends a ``neural`` clause (``services/search/semantic_clause.py``). Neither is moved
here: ``server_side = True`` tells callers to keep using them. The explicit
``embed_documents``/``embed_query`` calls go through ``_predict`` and serve the two places that
need a vector in Python: chat's semantic cache and the parity check's reference vectors.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from typing import Any

from opensearchpy.exceptions import OpenSearchException
from sqlalchemy.exc import SQLAlchemyError

from app.core.exceptions import ServiceUnavailableError

from . import telemetry
from .types import PROVIDER_OPENSEARCH
from .types import EmbeddingProviderError
from .types import EmbeddingSpec
from .types import ProviderHealth

logger = logging.getLogger(__name__)


class OpenSearchEmbeddingProvider:
    """ML Commons-hosted model, reached through the OpenSearch client."""

    server_side = True

    def __init__(self, spec: EmbeddingSpec | None = None) -> None:
        """Initialize the OpenSearchEmbeddingProvider."""
        self._spec = spec

    @property
    def spec(self) -> EmbeddingSpec:
        """Resolve the embedding spec on first use.

        Resolved on first use: it reads the DB-backed model choice, which the hot paths
        (bulk writes, every search) never need when they only ask ``server_side``.
        """
        if self._spec is None:
            from .factory import active_catalog_model
            from .factory import spec_for

            self._spec = spec_for(active_catalog_model(), PROVIDER_OPENSEARCH)
        return self._spec

    def _model_id(self) -> str | None:
        from app.services.search.ml_model_service import get_ml_model_service

        return get_ml_model_service().get_active_model_id()

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed via ``POST /_plugins/_ml/models/{id}/_predict``.

        Raises:
            EmbeddingProviderError: No deployed model, no client, or a failed call.
        """
        if not texts:
            return []
        from app.services.opensearch_service import get_opensearch_client

        started = time.perf_counter()
        model_id = self._model_id()
        client = get_opensearch_client()
        if not model_id or not client:
            telemetry.count_embedding_error(PROVIDER_OPENSEARCH, "no_model")
            raise EmbeddingProviderError("No deployed ML Commons model", reason="no_model")
        try:
            response = client.transport.perform_request(
                "POST",
                f"/_plugins/_ml/models/{model_id}/_predict",
                body={
                    "text_docs": list(texts),
                    "return_number": True,
                    "target_response": ["sentence_embedding"],
                },
            )
        except OpenSearchException as exc:
            telemetry.count_embedding_error(PROVIDER_OPENSEARCH, "request")
            raise EmbeddingProviderError(
                f"ML Commons predict failed ({type(exc).__name__})", reason="request"
            ) from exc
        vectors = _parse_predict(response)
        if len(vectors) != len(texts):
            telemetry.count_embedding_error(PROVIDER_OPENSEARCH, "bad_response")
            raise EmbeddingProviderError(
                f"ML Commons returned {len(vectors)} vectors for {len(texts)} texts",
                reason="bad_response",
            )
        telemetry.observe_embedding(PROVIDER_OPENSEARCH, "document", time.perf_counter() - started)
        return vectors

    def embed_query(self, text: str) -> list[float]:
        """Embed one text via ``_predict``."""
        return self.embed_documents([text])[0]

    def health(self) -> ProviderHealth:
        """Healthy when an ML Commons model is active (deployment is verified elsewhere)."""
        try:
            model_id = self._model_id()
        except (OpenSearchException, ServiceUnavailableError, SQLAlchemyError) as exc:
            return ProviderHealth(ok=False, detail=f"model lookup failed ({type(exc).__name__})")
        if not model_id:
            return ProviderHealth(ok=False, detail="no active ML Commons model")
        return ProviderHealth(ok=True, detail=f"ML Commons model {model_id}")


def _parse_predict(response: dict[str, Any]) -> list[list[float]]:
    """One ``sentence_embedding`` vector per ``inference_results`` entry, in order."""
    vectors: list[list[float]] = []
    for result in response.get("inference_results") or []:
        for item in result.get("output") or []:
            data = item.get("data")
            if isinstance(data, list) and data:
                vectors.append([float(x) for x in data])
                break
    return vectors
