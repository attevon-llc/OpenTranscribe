"""Reads of the chunk plane go through the READ alias, rewrites through the WRITE alias (#1232 A).

``transcript_chunks`` is the write alias: during a rebuild and through the rollback window it
spans two indices, so a search, count or aggregation through it returns every chunk twice, and a
kNN query across two vector dimensions fails outright. ``transcript_search`` (the read alias)
always names exactly one index. The other direction is a leak: a ``delete_by_query`` or
``update_by_query`` through the read alias misses the building index, so an ACL revoke or an
erasure issued mid-build is undone by the swap. A by-id read (``mget``/``get``) through an alias
with two members is refused by OpenSearch, so it must name a concrete index.

Since #978 SM-B the chunk plane is one index FAMILY per vector space, and three more rules hold:

* a reader takes its alias from the tenant's ``SpaceHandle`` (``handle.read_alias``), never from
  ``read_alias()``: the call names the original family and would send one tenant's query into
  another tenant's vector space;
* ``transcript_chunks_all`` (``all_alias()``) is the REWRITE alias with no write index: it may
  be used to rewrite, delete, count and survey, never to bulk-index or read by id, and no module
  that touches it builds a semantic (kNN or ``neural``) leg;
* no code names a concrete family index (``transcript_chunks__<space>_0001``) outside
  ``chunk_index_topology.py``.

The sweep is over the source, the shape of ``test_chunk_plane_compat_arm.py``: a NEW call site
that picks the wrong alias fails here. Deliberate exceptions carry a written reason, and an
entry that no longer matches fails, so the list only shrinks.
"""

from __future__ import annotations

import ast
import functools
from pathlib import Path

from tests.fixtures.repo_scan import cached_scan

APP = Path(__file__).resolve().parents[4] / "backend" / "app"

_READS = {"search", "msearch", "count", "create_pit"}
#: What the global rewrite alias may be used for (surveys are size-0 searches).
_ALL_ALIAS_OK = {"search", "count", "update_by_query", "delete_by_query"}
_REWRITES = {"delete_by_query", "update_by_query", "bulk", "index", "delete", "update"}
_BY_ID = {"mget", "get"}

#: ``<module>::<function>::<call>`` -> why it is right.
_ALLOWED: dict[str, str] = {
    "services/search/tenant_move.py::delete_tenant_documents::count": (
        "proves the residual of a tenant's delete through the FAMILY's write alias, the alias "
        "the delete used, so a retained or building index of that family is counted too; it is "
        "one family's alias, never the original family's by accident (a tenant move names it)"
    ),
}
# The erasure verifier (``indexing/chunk_plane.count_file_documents``) and the erasure
# residual count (``erasure_receipt/stores_external.py``) count through the WRITE alias on
# purpose, so a building or retained index is measured too; neither names the alias
# expression this sweep matches, so neither needs an entry.


def _is_write_name(node: ast.AST) -> bool:
    if isinstance(node, ast.Attribute) and node.attr == "OPENSEARCH_CHUNKS_INDEX":
        return True
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute | ast.Name)
        and getattr(node.func, "attr", getattr(node.func, "id", None)) == "write_alias"
    )


def _is_read_name(node: ast.AST) -> bool:
    if isinstance(node, ast.Name | ast.Attribute) and (
        getattr(node, "id", None) == "CHUNKS_ALIAS_NAME"
        or getattr(node, "attr", None) == "CHUNKS_ALIAS_NAME"
    ):
        return True
    return (
        isinstance(node, ast.Call)
        and getattr(node.func, "attr", getattr(node.func, "id", None)) == "read_alias"
    )


def _is_all_name(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and getattr(node.func, "attr", getattr(node.func, "id", None)) == "all_alias"
    )


def _classify(expr: ast.AST, local: dict[str, str]) -> str | None:
    if _is_all_name(expr):
        return "all"
    if _is_write_name(expr):
        return "write"
    if _is_read_name(expr):
        return "read"
    if isinstance(expr, ast.Name):
        return local.get(expr.id)
    return None


@functools.cache
def _findings() -> dict[str, str]:
    return cached_scan(f"{__name__}.findings", _sweep_findings)


def _sweep_findings() -> dict[str, str]:
    found: dict[str, str] = {}
    for path in sorted(APP.rglob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        rel = path.relative_to(APP).as_posix()
        for func in ast.walk(tree):
            if not isinstance(func, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            local: dict[str, str] = {}
            for node in ast.walk(func):
                if isinstance(node, ast.Assign) and len(node.targets) == 1:
                    target = node.targets[0]
                    kind = _classify(node.value, local)
                    if isinstance(target, ast.Name) and kind:
                        local[target.id] = kind
            for node in ast.walk(func):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                    continue
                method = node.func.attr
                index_kw = next((k.value for k in node.keywords if k.arg == "index"), None)
                if index_kw is None:
                    continue
                kind = _classify(index_kw, local)
                wrong = (
                    (method in _READS and kind == "write")
                    or (method in _REWRITES and kind == "read")
                    or (method in _BY_ID and kind in {"write", "read"})
                    or (kind == "all" and method in (_BY_ID | _REWRITES) - _ALL_ALIAS_OK)
                )
                if wrong:
                    found[f"{rel}::{func.name}::{method}"] = f"{kind} alias used for {method}"
    return found


def test_no_chunk_read_goes_through_the_write_alias_and_no_rewrite_through_the_read_alias():
    unexpected = {k: v for k, v in _findings().items() if k not in _ALLOWED}
    assert unexpected == {}, (
        "Use chunk_index_topology.read_alias() for searches/counts/aggregations, the write "
        "alias for rewrites and deletes, and a concrete index for mget/get:\n"
        + "\n".join(f"  {k}: {v}" for k, v in sorted(unexpected.items()))
    )


def test_every_allowlist_entry_still_matches_a_call_site():
    stale = sorted(set(_ALLOWED) - set(_findings()))
    assert stale == [], f"Stale allowlist entries (delete them): {stale}"


def test_the_sweep_classifies_a_local_bound_to_the_write_alias():
    """Guard the guard: a read through a local named after the setting is caught."""
    source = (
        "def f(client):\n"
        "    name = settings.OPENSEARCH_CHUNKS_INDEX\n"
        "    return client.search(index=name, body={})\n"
    )
    func = ast.parse(source).body[0]
    assert isinstance(func, ast.FunctionDef)
    assign, ret = func.body
    assert isinstance(assign, ast.Assign) and isinstance(ret, ast.Return)
    local = {"name": _classify(assign.value, {}) or ""}
    assert isinstance(ret.value, ast.Call)
    assert _classify(ret.value.keywords[0].value, local) == "write"


#: Modules that may still call ``read_alias()`` (the ORIGINAL family's alias) and why. Every other
#: module takes a tenant's alias from ``space_routing.resolve(...).read_alias``.
_ORIGINAL_FAMILY_ONLY: dict[str, str] = {
    "services/search/space_routing.py": "builds the original family's handle",
    "services/search/index_admin.py": "creates and maintains the original family's index and log text",
    "services/search/neural_bootstrap.py": (
        "degraded-vector survey of the original family; named spaces are repaired by their own run"
    ),
    "services/search/embedding_provenance.py": (
        "the per-space provenance survey: names a space explicitly or surveys the original family"
    ),
}


def _calls_named(tree: ast.AST, name: str) -> list[ast.Call]:
    return [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and getattr(n.func, "attr", getattr(n.func, "id", None)) == name
    ]


def _bare_read_alias_calls(tree: ast.AST) -> list[ast.Call]:
    return [c for c in _calls_named(tree, "read_alias") if not c.args and not c.keywords]


def _bare_read_alias_modules() -> list[str]:
    return [
        path.relative_to(APP).as_posix()
        for path in sorted(APP.rglob("*.py"))
        if path.name != "chunk_index_topology.py"
        and _bare_read_alias_calls(ast.parse(path.read_text()))
    ]


def test_no_search_chat_or_api_module_reads_the_original_familys_alias_by_accident():
    """A tenant's alias comes from its SpaceHandle (also catches facets, did-you-mean,
    highlights, field options and every reader added later)."""
    found = set(cached_scan(f"{__name__}.bare_read_alias_modules", _bare_read_alias_modules))
    assert sorted(found - set(_ORIGINAL_FAMILY_ONLY)) == [], (
        "These take the original family's alias for a tenant's read; use "
        "space_routing.resolve(organization_id).read_alias"
    )
    assert sorted(set(_ORIGINAL_FAMILY_ONLY) - found) == [], "Stale entry: delete it"


def _rewrite_alias_semantic_offenders() -> list[str]:
    offenders = []
    for path in sorted(APP.rglob("*.py")):
        tree = ast.parse(path.read_text())
        if _calls_named(tree, "all_alias") and _calls_named(tree, "semantic_clause"):
            offenders.append(path.relative_to(APP).as_posix())
    return offenders


def test_a_module_that_uses_the_rewrite_alias_builds_no_semantic_leg():
    offenders = cached_scan(
        f"{__name__}.rewrite_alias_semantic_offenders", _rewrite_alias_semantic_offenders
    )
    assert offenders == [], (
        f"A kNN or neural body may only target a SpaceHandle.read_alias: {offenders}"
    )


def _docstring_nodes(tree: ast.AST) -> set[int]:
    nodes: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                nodes.add(id(first.value))
    return nodes


def _concrete_family_name_offenders() -> list[str]:
    offenders = []
    for path in sorted(APP.rglob("*.py")):
        if path.name == "chunk_index_topology.py":
            continue
        tree = ast.parse(path.read_text())
        docs = _docstring_nodes(tree)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docs
                and ("transcript_chunks__" in node.value or "transcript_search__" in node.value)
            ):
                offenders.append(f"{path.relative_to(APP).as_posix()}: {node.value!r}")
    return offenders


def test_no_code_names_a_concrete_family_index_outside_the_topology():
    offenders = cached_scan(
        f"{__name__}.concrete_family_name_offenders", _concrete_family_name_offenders
    )
    assert offenders == [], f"Ask chunk_index_topology for a family's names: {offenders}"


def test_the_sweep_flags_a_bulk_write_through_the_rewrite_alias():
    source = "def f(client):\n    client.bulk(index=all_alias(), body=[])\n"
    func = ast.parse(source).body[0]
    assert isinstance(func, ast.FunctionDef)
    statement = func.body[0]
    assert isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call)
    call = statement.value
    assert _classify(call.keywords[0].value, {}) == "all"
    assert "bulk" in (_BY_ID | _REWRITES) - _ALL_ALIAS_OK
