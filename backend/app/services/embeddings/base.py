"""The provider protocol every embedding adapter implements (#1232)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from .types import EmbeddingSpec
from .types import ProviderHealth


class EmbeddingProvider(Protocol):
    """Turns text into vectors of one :class:`EmbeddingSpec`.

    ``server_side`` is a capability, not a name check: True means the vectors are computed
    inside OpenSearch (ingest pipeline at write time, ``neural`` clause at query time), so
    callers attach the pipeline instead of calling :meth:`embed_documents`.
    """

    server_side: bool

    @property
    def spec(self) -> EmbeddingSpec:
        """The vector space this provider produces."""
        ...

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed a bounded batch, one vector per text, in order.

        Raises:
            EmbeddingProviderError: The provider could not embed the batch.
        """
        ...

    def embed_query(self, text: str) -> list[float]:
        """Embed one search query on the interactive path (short timeout).

        Raises:
            EmbeddingProviderError: The provider could not embed the query.
        """
        ...

    def health(self) -> ProviderHealth:
        """Cheap liveness and identity check; never raises."""
        ...
