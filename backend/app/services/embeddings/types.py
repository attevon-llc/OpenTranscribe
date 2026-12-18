"""Value types of the embedding-provider seam (#1232)."""

from __future__ import annotations

from dataclasses import dataclass

from app.core.exceptions import SearchIndexError

#: Provider names, as accepted by ``SEARCH_EMBEDDING_PROVIDER``.
PROVIDER_OPENSEARCH = "opensearch"
PROVIDER_REMOTE = "remote"

#: The only vector space the chunk index accepts (``services/search/notes/embedding-models.md``).
SPACE_TYPE = "cosinesimil"


@dataclass(frozen=True)
class EmbeddingSpec:
    """Identity of a vector space: two providers with equal specs must produce equal vectors.

    Attributes:
        model: Hugging Face repo id, e.g. ``sentence-transformers/all-MiniLM-L6-v2``.
        revision: Hugging Face commit sha when known.
        dimension: Vector width.
        window_tokens: Tokens embedded per text, ``[CLS]``/``[SEP]`` included. 128 matches
            what the OpenSearch catalog model embeds today (``ingest_artifacts/sizing.py``).
        space_type: Always ``cosinesimil``.
        provider: ``opensearch`` | ``remote``.
    """

    model: str
    revision: str | None
    dimension: int
    window_tokens: int
    space_type: str
    provider: str


@dataclass(frozen=True)
class ProviderHealth:
    """Result of a provider's own health check."""

    ok: bool
    detail: str


class EmbeddingProviderError(SearchIndexError):
    """A provider could not embed. ``reason`` is a bounded metric label (never message text).

    Subclasses ``SearchIndexError`` so an indexing task fails through the existing retry and
    sweep path (#495) instead of writing documents without vectors.
    """

    def __init__(self, message: str, *, reason: str, retry_after_s: float | None = None) -> None:
        """Initialize the EmbeddingProviderError."""
        super().__init__(message)
        self.reason = reason
        #: The server's ``Retry-After`` in seconds, when it named one (RFC 9110 section 10.2.3).
        self.retry_after_s = retry_after_s
