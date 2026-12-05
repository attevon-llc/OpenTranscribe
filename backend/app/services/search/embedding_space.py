"""Which embedding space wrote a chunk-plane vector (#1076 SQ-M, consumed by #978 SM-*).

The original index family stamps :data:`DEFAULT_EMBEDDING_SPACE`; a named family of #978 SM-B
stamps its own space key (``space_routing.SpaceHandle.stamp``). The field exists now, in the one mapping change,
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


def stamp_embedding_space(
    documents: Iterable[dict[str, Any]], space: str = DEFAULT_EMBEDDING_SPACE
) -> None:
    """Stamp ``space`` on every document that does not name one already.

    A named family's writers pass its key (``space_routing.SpaceHandle.stamp``); the original
    family keeps the default, the value every document written before the field holds.
    """
    for document in documents:
        document.setdefault(EMBEDDING_SPACE_FIELD, space)
