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

APP = Path(__file__).resolve().parents[3] / "backend" / "app"

_READS = {"search", "msearch", "count"}
#: What the global rewrite alias may be used for (surveys are size-0 searches).
_ALL_ALIAS_OK = {"search", "count", "update_by_query", "delete_by_query"}
_REWRITES = {"delete_by_query", "update_by_query", "bulk", "index", "delete", "update"}
_BY_ID = {"mget", "get"}

#: ``<module>::<function>::<call>`` -> why it is right.
_ALLOWED: dict[str, str] = {}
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


#: The modules whose chunk-plane reads are one tenant's: their alias comes from a SpaceHandle.
_TENANT_READERS = (
    "services/search/hybrid_search_service.py",
    "services/search/collapse_bodies.py",
    "services/search/collapsed_search.py",
    "services/search/two_phase_search.py",
    "services/search/split_bm25.py",
    "services/search/suggestions.py",
    "services/search/summary_plane_search.py",
    "services/search/chunk_retrieval.py",
    "services/search/semantic_clause.py",
)


def _calls_named(tree: ast.AST, name: str) -> list[ast.Call]:
    return [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and getattr(n.func, "attr", getattr(n.func, "id", None)) == name
    ]


def _tenant_reader_files() -> list[Path]:
    return [APP / rel for rel in _TENANT_READERS] + sorted((APP / "services/chat").rglob("*.py"))


def test_tenant_readers_never_call_the_original_familys_read_alias():
    offenders = [
        path.relative_to(APP).as_posix()
        for path in _tenant_reader_files()
        if _calls_named(ast.parse(path.read_text()), "read_alias")
    ]
    assert offenders == [], (
        "These readers are one tenant's: take the alias from space_routing.resolve(...)"
        f".read_alias, not chunk_index_topology.read_alias(): {offenders}"
    )


def test_a_module_that_uses_the_rewrite_alias_builds_no_semantic_leg():
    offenders = []
    for path in sorted(APP.rglob("*.py")):
        tree = ast.parse(path.read_text())
        if _calls_named(tree, "all_alias") and _calls_named(tree, "semantic_clause"):
            offenders.append(path.relative_to(APP).as_posix())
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


def test_no_code_names_a_concrete_family_index_outside_the_topology():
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
