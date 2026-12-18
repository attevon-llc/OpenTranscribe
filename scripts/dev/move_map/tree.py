"""Two small helpers over a LibCST tree: walk it, and swap nodes for new ones.

The rewriters find their nodes with a plain walk over ``CSTNode.children`` and put the new
nodes in with ``CSTNode.deep_replace`` (LibCST 1.9.0, "Nodes":
https://libcst.readthedocs.io/en/latest/nodes.html). They do not subclass ``CSTTransformer``:
a rewrite here must be computed from the ORIGINAL node (a relative import means something else
once its dots are rewritten), and a transformer hands ``leave_*`` the already-updated one.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator

import libcst as cst


def walk(
    node: cst.CSTNode, stop_below: Callable[[cst.CSTNode], bool] | None = None
) -> Iterator[cst.CSTNode]:
    """Every node of a tree, a parent before its children.

    ``stop_below`` names nodes whose children are not visited: an outermost match hides the
    matches nested inside it.
    """
    yield node
    if stop_below is not None and stop_below(node):
        return
    for child in node.children:
        yield from walk(child, stop_below)


def replace_all(module: cst.Module, pairs: list[tuple[cst.CSTNode, cst.CSTNode]]) -> cst.Module:
    """``module`` with each ``old`` node swapped for its ``new`` one, by identity.

    The pairs must be in walk order (a parent before a node inside it), and a ``new`` node
    must still hold, by identity, every later ``old`` node that was inside its ``old`` one:
    replacing a node rebuilds its ancestors and nothing else.
    """
    for old, new in pairs:
        module = cst.ensure_type(module.deep_replace(old, new), cst.Module)
    return module
