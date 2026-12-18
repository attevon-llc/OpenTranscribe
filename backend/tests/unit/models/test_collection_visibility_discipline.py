"""Nothing may ask the ``collection`` table which collections a caller can see (#1275).

``services/collection_visibility`` is the one place that answers "which collections may this
caller see, and which files does that make readable". A restricted collection (a member list,
the creator and org admins) is only hidden if EVERY surface that names a collection asks there:
one raw ``query(Collection)`` / ``select(Collection)`` / ``join(Collection)`` beside it names a
collection the caller was never meant to learn exists.

This gate AST-scans ``app/`` for the three shapes, and each finding must be allowlisted under
``"<path relative to app/>::<enclosing function>"`` with a written reason. Legitimate reasons are
a lookup by an identity the caller already holds and authorizes separately (``A``), an
owner-only surface that cannot reach a restricted collection (``O``), a write or cleanup that
names no collection to the caller (``W``), and the module that implements the rule (``M``). A
stale entry (the site is gone) fails the run, so the list cannot rot into a blanket exemption.
"""

from __future__ import annotations

import ast
from pathlib import Path

_APP_ROOT = Path(__file__).resolve().parents[3] / "app"

#: Where the rule is implemented; it reads the table by definition.
_EXCLUDED_FILES = {
    "services/media_collections/collection_visibility.py",
    "services/media_collections/collection_visibility_queries.py",
    "services/access/permission_service.py",
    "services/access/permission_queries.py",
}


def _enclosing_function_names(tree: ast.AST) -> dict[int, str]:
    names: dict[int, str] = {}

    def visit(node: ast.AST, current: str) -> None:
        for child in ast.iter_child_nodes(node):
            inner = current
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                inner = child.name
            names[id(child)] = inner
            visit(child, inner)

    visit(tree, "<module>")
    return names


#: Modules the ORM class is imported from; an ``as`` alias of it is the same table.
_MODEL_MODULES = {"app.models", "app.models.collection"}


def _collection_names(tree: ast.AST) -> set[str]:
    """``Collection`` plus every name the module imports the ORM class under."""
    names = {"Collection"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in _MODEL_MODULES:
            names.update(a.asname for a in node.names if a.name == "Collection" and a.asname)
    return names


def _is_collection_name(node: ast.AST, names: set[str]) -> bool:
    """``Collection`` or ``Collection.<column>``: the ORM class, never ``SpeakerCollection``."""
    if isinstance(node, ast.Name):
        return node.id in names
    return (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id in names
    )


def _is_table_read(node: ast.AST, names: set[str]) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
    return name in {"query", "select", "join", "outerjoin"} and any(
        _is_collection_name(arg, names) for arg in node.args
    )


def scan_source(source: str, rel_path: str) -> set[str]:
    """Return the ``"<path>::<function>"`` keys of every table read in ``source``."""
    tree = ast.parse(source)
    enclosing = _enclosing_function_names(tree)
    names = _collection_names(tree)
    return {
        f"{rel_path}::{enclosing.get(id(node), '<module>')}"
        for node in ast.walk(tree)
        if _is_table_read(node, names)
    }


def scan_tree() -> set[str]:
    found: set[str] = set()
    for path in sorted(_APP_ROOT.rglob("*.py")):
        rel = path.relative_to(_APP_ROOT).as_posix()
        if rel in _EXCLUDED_FILES or rel.startswith(("models/", "schemas/")):
            continue
        found |= scan_source(path.read_text(), rel)
    return found


#: ``key -> reason``; see the module docstring for the classes.
ALLOWLIST: dict[str, str] = {
    "services/accounts/user_deletion_queries.py::deattribute_org_collections": (
        "W: account deletion de-attributes the user's organization collections; it updates "
        "rows, it names no collection to anyone"
    ),
    "services/accounts/user_deletion_queries.py::personal_collection_ids": (
        "W: account deletion reads the ids of the user's own collections only to delete their "
        "members; it names no collection to anyone"
    ),
    "services/accounts/user_deletion_queries.py::delete_collections_of_user": (
        "W: account deletion removes the user's personal collections; it deletes rows, it names "
        "no collection to anyone"
    ),
    "services/media_collections/collection_queries.py::ids_in_tenant_of_user": (
        "A: narrows ids PermissionService.get_accessible_collection_ids already derived from "
        "collection_visibility to the caller's own tenant"
    ),
    "services/media_collections/collection_queries.py::ids_matching": (
        "A: narrows ids PermissionService.get_accessible_collection_ids already derived from "
        "collection_visibility to the request's tenant"
    ),
    "services/media_collections/collection_queries.py::page_own_collection_ids": (
        "A: pages the caller's accessible ids from collection_visibility, intersected with the "
        "tenant"
    ),
    "services/media_collections/collection_queries.py::page_matching_ids": (
        "A: pages the caller's accessible ids from collection_visibility, intersected with the "
        "tenant"
    ),
    "services/media_collections/collection_queries.py::collections_for_listing": (
        "A: loads the page of ids list_collections derived from collection_visibility, "
        "re-gated by the tenant predicate"
    ),
    "services/media_collections/collection_queries.py::collections_with_owners": (
        "A: loads only the ids _explicitly_shared_entries derived from the predicate"
    ),
    "services/media_collections/collection_queries.py::collections_holding_files": (
        "A: restricted to visible_collection_ids in the same statement"
    ),
    "services/media_collections/collection_queries.py::collection_name_taken_for_creator": (
        "W: the same-name check inside the tenant before an insert; the 400 echoes the name the "
        "caller just submitted and no other field (the accepted name-exists residual, Q6)"
    ),
    "services/media_collections/collection_queries.py::collection_name_taken_in_tenant_of": (
        "W: the same-name check inside the tenant before a rename; the 400 echoes the name the "
        "caller just submitted (Q6); the collection itself was authorized by "
        "get_collection_by_uuid_with_sharing"
    ),
    "services/media_collections/collection_queries.py::labels_for_ids": (
        "A: labels only the ids search/facet_collections.py already narrowed to "
        "visible_collection_ids"
    ),
    "services/media_collections/collection_queries.py::ids_named_among": (
        "A: restricted to the ids query_syntax_apply derived from visible_collection_ids, in the "
        "same statement"
    ),
    "services/summaries/summary_prompt_queries.py::linked_collection_rows": (
        "O: lists the collections linked to the caller's own prompts and filters on "
        "Collection.user_id == the caller, so it can only show collections they created"
    ),
    "services/tags/auto_label_queries.py::tenant_collection_names": (
        "W: auto-label reads the tenant's collection names only to REFUSE an LLM suggestion "
        "that matches one the file owner cannot use; the result is a boolean that is never shown"
    ),
    "services/privacy/gdpr_erasure_queries.py::deattribute_user_org_collections": (
        "W: Art. 17 erasure de-attributes the subject's organization collections"
    ),
    "services/privacy/gdpr_erasure_queries.py::deattribute_member_collections": (
        "W: Art. 17 erasure of one member's organization rows"
    ),
    "services/privacy/gdpr_erasure_queries.py::organization_collections": (
        "W: Art. 17 erasure of an organization deletes its collections"
    ),
    "services/holds/content_hold_queries.py::collection_by_uuid": (
        "A: the target of a platform legal hold, looked up by the uuid the operator submitted; "
        "its one caller (api/endpoints/holds/admin_holds.py::place_admin_hold) is behind "
        "get_current_admin_user, and a platform hold reaches every tenant by design"
    ),
    "services/privacy/export_collect_queries.py::collections_by_file": (
        "O: the data-subject export (#1132) lists, per file, only the collections the subject "
        "created (Collection.user_id == the subject), so it can only name collections they own"
    ),
    "services/summaries/summary_prompt_queries.py::collection_default_prompt_uuid": (
        "A: applies the default summary prompt of a collection the file is already in, for the "
        "file's own summary; no collection is named to any caller"
    ),
}


def test_every_collection_table_read_is_allowlisted_with_a_reason():
    found = scan_tree()
    missing = sorted(found - set(ALLOWLIST))
    assert not missing, (
        "These sites read the collection table directly. Ask services/collection_visibility "
        "(visible_collection_ids, visible_collections_by_uuid, usable_collections) instead, or "
        "allowlist them with a reason:\n  " + "\n  ".join(missing)
    )


def test_no_allowlist_entry_is_stale():
    stale = sorted(set(ALLOWLIST) - scan_tree())
    assert not stale, (
        "These allowlist entries no longer match a site; delete them:\n  " + "\n  ".join(stale)
    )


def test_every_allowlist_entry_carries_a_real_reason():
    for key, reason in ALLOWLIST.items():
        assert reason[:2] in {"A:", "O:", "W:"} and len(reason) > 40, key


# --- the scanner itself: a detector that matches nothing reads like a clean tree --------


def test_scanner_fires_on_each_shape():
    source = (
        "def a(db):\n    return db.query(Collection).all()\n"
        "def b(db):\n    return db.query(Collection.id).all()\n"
        "def c():\n    return select(Collection)\n"
        "def d(q):\n    return q.join(Collection, Collection.id == 1)\n"
    )
    assert scan_source(source, "x.py") == {"x.py::a", "x.py::b", "x.py::c", "x.py::d"}


def test_scanner_sees_through_an_import_alias():
    source = (
        "from app.models.collection import Collection as CollectionModel\n"
        "def a(db):\n    return db.query(CollectionModel.id, CollectionModel.name).all()\n"
    )
    assert scan_source(source, "x.py") == {"x.py::a"}


def test_scanner_stays_clean_on_lookalikes():
    source = (
        "def a(db):\n    return db.query(SpeakerCollection).all()\n"
        "def b(db):\n    return db.query(CollectionMember).all()\n"
        "def c(db):\n    return db.query(Tag).filter(Collection.id == 1)\n"
        "from app.schemas.collection import Collection as CollectionSchema\n"
        "def d(db):\n    return db.query(CollectionSchema).all()\n"
    )
    assert scan_source(source, "x.py") == set()
