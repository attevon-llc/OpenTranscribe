"""Every post-index collection membership change re-stamps the chunk documents (#1076 SQ-F).

The collection facet counts the index's ``collection_ids``, which only
``update_file_access_index`` rewrites (it re-resolves membership from Postgres when it runs).
A handler that adds or removes members, or deletes a collection, without dispatching it leaves
the facet wrong until a reindex. The importers that add members at upload time are exempt:
the file is indexed afterwards, from ``media_file.collection_memberships``.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ENDPOINTS = Path(__file__).resolve().parents[2] / "app" / "api" / "endpoints"
_MEMBERSHIP_WRITES = {"CollectionMember", "remove_members", "delete"}
_FILES = (
    "media_collections/media_collections_membership.py",
    "media_collections/media_collections.py",
)


def _handlers_changing_membership(path: Path) -> list[tuple[str, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: list[tuple[str, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        if not any(
            isinstance(d, ast.Call)
            and isinstance(d.func, ast.Attribute)
            and d.func.attr in {"post", "put", "delete", "patch"}
            for d in node.decorator_list
        ):
            continue
        names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)} | {
            n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)
        }
        writes = bool(names & {"CollectionMember", "remove_members"}) or (
            "db" in names and "delete" in names and "collection" in names
        )
        if writes:
            found.append((node.name, ast.unparse(node)))
    return found


@pytest.mark.parametrize("filename", _FILES)
def test_membership_changing_handlers_dispatch_the_access_reindex(filename: str) -> None:
    handlers = _handlers_changing_membership(ENDPOINTS / filename)
    assert handlers, f"the sweep found no membership-changing handler in {filename}"
    missing = [name for name, src in handlers if "update_file_access_index" not in src]
    assert not missing, f"no update_file_access_index dispatch after a membership change: {missing}"
