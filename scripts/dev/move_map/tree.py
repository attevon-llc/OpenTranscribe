"""Two small helpers over a LibCST tree: walk it, and swap nodes for new ones.

The rewriters find their nodes with a plain walk over ``CSTNode.children`` and put the new
nodes in with one ``CSTTransformer`` pass (LibCST 1.9.0, "Visitors":
https://libcst.readthedocs.io/en/latest/visitors.html). The pass overrides ``on_leave``, the
hook the docs name for every node type, because it gets both the ORIGINAL node and the node
with its children already updated: a rewrite here is computed from the original (a relative
import means something else once its dots are rewritten) and must keep what was rewritten
below it.

Not ``CSTNode.deep_replace`` once per node: it rebuilds every node of the tree, so after the
first call no other node found before it is in the tree any more and only the first
replacement landed.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import cast

import libcst as cst
from libcst import CSTNodeT
from libcst.metadata import Assignment, MetadataWrapper, Scope, ScopeProvider

#: (the node as parsed, the same node with its children rewritten) -> the node to put there.
NewFor = Callable[[cst.CSTNode, cst.CSTNode], cst.CSTNode]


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


class _Swap(cst.CSTTransformer):
    def __init__(self, new_for: NewFor) -> None:
        super().__init__()
        self.new_for = new_for

    def on_leave(self, original_node: CSTNodeT, updated_node: CSTNodeT) -> CSTNodeT:
        return cast(CSTNodeT, self.new_for(original_node, updated_node))


def swap(module: cst.Module, new_for: NewFor) -> cst.Module:
    """``module`` after one pass in which ``new_for`` chooses the node that replaces each node.

    ``new_for`` returns its second argument to keep a node. Children are done before their
    parent, so a parent's new node is built from the second argument when the parent may hold
    other rewritten nodes.
    """
    return cst.ensure_type(module.visit(_Swap(new_for)), cst.Module)


def replace_all(module: cst.Module, new_nodes: dict[cst.CSTNode, cst.CSTNode]) -> cst.Module:
    """``module`` with each key node swapped for its value, every one of them.

    Keys are nodes of ``module`` (a ``CSTNode`` is equal only to itself), and no key is inside
    another key: the inner one would be lost.
    """
    return swap(module, lambda original, updated: new_nodes.get(original, updated))


class Names:
    """The expression a name was assigned, for a name with exactly one binding in its scope.

    Scope analysis is LibCST's ("Scope Metadata",
    https://libcst.readthedocs.io/en/latest/metadata.html#scope-metadata): a parameter or a
    second assignment that shadows the name makes it unknown. Computed on first use, because
    most files never ask. The module must be a freshly parsed one (no node in it twice).
    """

    def __init__(self, module: cst.Module) -> None:
        """Keep the module; its scopes are read when a name is first asked for."""
        self.module = module
        self._scopes: dict[cst.CSTNode, Scope | None] | None = None
        self._values: dict[cst.CSTNode, cst.BaseExpression] = {}

    def _load(self) -> dict[cst.CSTNode, Scope | None]:
        wrapper = MetadataWrapper(self.module, unsafe_skip_copy=True)
        for node in walk(self.module):
            if isinstance(node, cst.Assign) and len(node.targets) == 1:
                self._values[node.targets[0].target] = node.value
            elif isinstance(node, cst.AnnAssign) and node.value is not None:
                self._values[node.target] = node.value
        return dict(wrapper.resolve(ScopeProvider))

    def value(self, name: cst.Name) -> cst.BaseExpression | None:
        """What ``name`` (a use of it) was assigned; None when that is not one plain assignment."""
        if self._scopes is None:
            self._scopes = self._load()
        scope = self._scopes.get(name)
        if scope is None:
            return None
        bindings = list(scope[name.value])
        if len(bindings) != 1 or not isinstance(bindings[0], Assignment):
            return None
        return self._values.get(bindings[0].node)
