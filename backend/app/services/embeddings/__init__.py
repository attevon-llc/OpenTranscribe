"""Pluggable search-embedding providers: ``opensearch`` (default), ``local``, ``remote`` (#1232).

See this package's ``CLAUDE.md`` for the window and dtype parity rules.
"""

from .factory import get_embedding_provider
from .factory import reset_embedding_provider
from .types import EmbeddingProviderError
from .types import EmbeddingSpec

__all__ = [
    "EmbeddingProviderError",
    "EmbeddingSpec",
    "get_embedding_provider",
    "reset_embedding_provider",
]
