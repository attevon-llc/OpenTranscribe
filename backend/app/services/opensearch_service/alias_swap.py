"""Atomic alias moves: a pure ``POST /_aliases`` body builder plus the one call that sends it.

OpenSearch applies every action of one ``_aliases`` request "in a single atomic transaction",
so "there's no moment when the alias points to both indexes or to neither"
(https://docs.opensearch.org/latest/api-reference/alias/aliases-api/, OpenSearch 3.x; the
pinned server is 3.10.1). ``remove_index`` deletes a concrete index inside that same
transaction, which is what lets a concrete index be replaced by an alias of the same name
without a window in which a writer auto-creates it again. An alias has at most one write index
(``is_write_index``); a bulk ``index`` action through the alias lands only there
(https://docs.opensearch.org/latest/im-plugin/index-alias/).

Plane-agnostic on purpose (``docs/design/v080_search_embeddings_plan.md`` section 3.5): the chunk
plane uses it now (``services/search/chunk_index_topology.py``), and the speaker-plane cutover
adopts it instead of writing a second implementation.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from typing import Literal

ActionKind = Literal["add", "remove", "remove_index"]


@dataclass(frozen=True)
class AliasAction:
    """One entry of an ``_aliases`` ``actions`` array.

    Attributes:
        kind: ``add`` | ``remove`` | ``remove_index``.
        index: The concrete index the action names.
        alias: The alias (``None`` for ``remove_index``).
        is_write_index: For ``add`` only. ``None`` leaves the flag unstated.
    """

    kind: ActionKind
    index: str
    alias: str | None = None
    is_write_index: bool | None = None

    @classmethod
    def add(cls, index: str, alias: str, *, is_write_index: bool | None = None) -> AliasAction:
        """Point ``alias`` at ``index`` (or restate its write flag when it already does)."""
        return cls("add", index, alias, is_write_index)

    @classmethod
    def remove(cls, index: str, alias: str) -> AliasAction:
        """Take ``index`` out of ``alias``."""
        return cls("remove", index, alias)

    @classmethod
    def remove_index(cls, index: str) -> AliasAction:
        """Delete the concrete ``index`` inside the same atomic request."""
        return cls("remove_index", index)

    def to_body(self) -> dict[str, Any]:
        """This action as the API expects it."""
        params: dict[str, Any] = {"index": self.index}
        if self.alias is not None:
            params["alias"] = self.alias
        if self.kind == "add" and self.is_write_index is not None:
            params["is_write_index"] = self.is_write_index
        return {self.kind: params}


def build_aliases_body(actions: Sequence[AliasAction]) -> dict[str, Any]:
    """Build one ``_aliases`` request body.

    Raises:
        ValueError: no actions, a ``remove_index`` that names an alias, an alias action without
            one, or two indices claiming one alias's write flag in one request.
    """
    if not actions:
        raise ValueError("An _aliases request needs at least one action")
    writers: dict[str, str] = {}
    for action in actions:
        if action.kind == "remove_index":
            if action.alias is not None:
                raise ValueError("remove_index deletes an index; it names no alias")
            continue
        if not action.alias:
            raise ValueError(f"{action.kind} needs an alias")
        if action.kind == "add" and action.is_write_index:
            previous = writers.setdefault(action.alias, action.index)
            if previous != action.index:
                raise ValueError(
                    f"Alias {action.alias!r} can have only one write index "
                    f"({previous!r} and {action.index!r} both claim it)"
                )
    return {"actions": [action.to_body() for action in actions]}


def apply_alias_actions(client: Any, actions: Sequence[AliasAction]) -> None:
    """Send ``actions`` as ONE ``_aliases`` request; OpenSearch errors propagate.

    Args:
        client: An ``opensearchpy.OpenSearch`` client.
        actions: The moves, applied atomically.
    """
    client.indices.update_aliases(body=build_aliases_body(actions))
