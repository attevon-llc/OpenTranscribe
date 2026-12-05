"""Which embedding space wrote a chunk-plane vector (#1076 SQ-M, consumed by #978 SM-*).

Until the per-tenant spaces of #978 land there is exactly one space, so every document is
stamped with :data:`DEFAULT_EMBEDDING_SPACE`. The field exists now, in the one mapping change,
so the later per-space survey and tenant moves need no second rebuild. Documents written before
the field existed are stamped by the ``chunk_derived_fields_v1`` pipeline during the copy-mode
rebuild (``derived_fields.py``), which reads this constant too.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

EMBEDDING_SPACE_FIELD = "embedding_space"

#: The single space of an instance that has not enabled per-tenant spaces.
DEFAULT_EMBEDDING_SPACE = "default"


def stamp_embedding_space(documents: Iterable[dict[str, Any]]) -> None:
    """Stamp the default space on every document that does not name one already."""
    for document in documents:
        document.setdefault(EMBEDDING_SPACE_FIELD, DEFAULT_EMBEDDING_SPACE)
