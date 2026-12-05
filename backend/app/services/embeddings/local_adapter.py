"""In-process CPU embedding with sentence-transformers (#1232).

Uses the already-pinned ``sentence-transformers`` with its default torch backend. The plan
named ``backend="onnx"``, but in sentence-transformers 5.x that backend needs ``optimum``,
which is not pinned (https://sbert.net/docs/sentence_transformer/usage/efficiency.html);
adding it is a separate dependency decision. ``max_seq_length`` is set to the spec's window,
which makes the model truncate at the token level exactly as OpenSearch does (special tokens
included), so no client-side cut is needed here.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Sequence
from typing import TYPE_CHECKING
from typing import Any

from . import telemetry
from .types import PROVIDER_LOCAL
from .types import EmbeddingProviderError
from .types import EmbeddingSpec
from .types import ProviderHealth

if TYPE_CHECKING:
    from sentence_transformers import SentenceTransformer

#: Bounds a stalled Hub round trip (~90 MB model, normally served from the cache).
_MODEL_LOAD_TIMEOUT_S = 60.0
#: Largest batch handed to ``encode`` at once.
_BATCH_SIZE = 32


class LocalEmbeddingProvider:
    """sentence-transformers model loaded lazily in this process."""

    server_side = False

    def __init__(self, spec: EmbeddingSpec) -> None:
        self.spec = spec
        self._model: SentenceTransformer | None = None
        self._lock = threading.Lock()

    def _load(self) -> SentenceTransformer:
        with self._lock:
            if self._model is not None:
                return self._model
            from sentence_transformers import SentenceTransformer

            from app.utils.hf_hub_offline import hf_offline_requested
            from app.utils.hf_hub_offline import load_with_timeout

            kwargs: dict[str, Any] = {"device": "cpu"}
            if self.spec.revision:
                kwargs["revision"] = self.spec.revision
            if hf_offline_requested():
                kwargs["local_files_only"] = True
            model = load_with_timeout(
                lambda: SentenceTransformer(self.spec.model, **kwargs),
                timeout=_MODEL_LOAD_TIMEOUT_S,
                label=f"local search embedding model {self.spec.model}",
            )
            model.max_seq_length = self.spec.window_tokens
            self._model = model
            return model

    def _load_checked(self) -> SentenceTransformer:
        try:
            return self._load()
        except Exception as exc:  # any load failure is one provider error
            telemetry.count_embedding_error(PROVIDER_LOCAL, "model_load")
            raise EmbeddingProviderError(
                f"Local embedding model failed to load ({type(exc).__name__})",
                reason="model_load",
            ) from exc

    def _encode(self, texts: Sequence[str], kind: str) -> list[list[float]]:
        if not texts:
            return []
        started = time.perf_counter()
        model = self._load_checked()
        try:
            matrix = model.encode(
                list(texts), batch_size=_BATCH_SIZE, convert_to_numpy=True, show_progress_bar=False
            )
        except Exception as exc:  # any inference failure is one provider error
            telemetry.count_embedding_error(PROVIDER_LOCAL, "inference")
            raise EmbeddingProviderError(
                f"Local embedding failed ({type(exc).__name__})", reason="inference"
            ) from exc
        telemetry.observe_embedding(PROVIDER_LOCAL, kind, time.perf_counter() - started)
        return [[float(x) for x in row] for row in matrix]

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed a batch in-process."""
        return self._encode(texts, "document")

    def embed_query(self, text: str) -> list[float]:
        """Embed one query in-process."""
        return self._encode([text], "query")[0]

    def health(self) -> ProviderHealth:
        """Healthy once the model loads and reports the spec's dimension."""
        try:
            dimension = self._load_checked().get_sentence_embedding_dimension()
        except EmbeddingProviderError:
            return ProviderHealth(ok=False, detail="model load failed")
        if dimension != self.spec.dimension:
            return ProviderHealth(
                ok=False, detail=f"model dimension {dimension} != expected {self.spec.dimension}"
            )
        return ProviderHealth(ok=True, detail=f"{self.spec.model} loaded ({dimension}d)")
