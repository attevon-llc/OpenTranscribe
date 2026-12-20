"""No code path may read the platform-admin flag to skip a tenant gate (issue #1122).

``User.is_admin`` used to be consulted in front of every tenant gate, so one admin
credential read, edited and deleted every tenant's content by UUID. The content bypass now
lives in exactly one place, ``PlatformBypass.allows`` (``services/access/platform_bypass.py``),
which a site calls AFTER it has loaded the row, passing the row's own tenant.

This gate keeps it that way. It AST-scans ``app/api``, ``app/services`` and ``app/utils``
for every shape that reintroduces a bypass:

  * an ``.is_admin`` attribute read (``current_user.is_admin``, ``ctx.user.is_admin``)
    and ``getattr(x, "is_admin")``;
  * an ``is_admin=`` / ``allow_admin=`` keyword argument;
  * a bare ``get_file_by_uuid(`` lookup in ``app/api`` (it never reaches the tenant gate).

Each finding must be allowlisted under ``"<path relative to app/>::<enclosing function>"``
with a written reason. Only three classes of reason are legitimate, and every entry says which:

  * ``N`` -- not the platform-admin flag at all: an unrelated field that shares the name
    (an LDAP probe result's ``is_admin``).

  * ``P`` -- a platform OPERATION: the route is admin-gated as a whole, returns no tenant
    content (or is reached only after the chokepoint passed), and an admin needs it to run
    the deployment.
  * ``Q`` -- quarantine-review visibility: whether a taken-down row inside an already
    tenant-scoped result is shown. It never widens tenant scope.

A new entry here is a new place a platform admin can act without a tenant check. Write the
reason like you mean it. A STALE entry (the site is gone) fails the run, so the list cannot
rot into a blanket exemption.
"""

from __future__ import annotations

import ast
from pathlib import Path

from tests.fixtures.repo_scan import cached_scan

_APP_ROOT = Path(__file__).resolve().parents[3] / "app"

_SCANNED_DIRS = ("api", "services", "utils")

#: The module that IMPLEMENTS the gate reads the flag by definition.
_EXCLUDED_FILES = {"services/access/platform_bypass.py"}

_FLAG_KWARGS = {"is_admin", "allow_admin"}


def _enclosing_function_names(tree: ast.AST) -> dict[int, str]:
    """Map every node id to the name of its innermost enclosing function."""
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


def _is_getattr_of_flag(call: ast.Call) -> bool:
    return (
        isinstance(call.func, ast.Name)
        and call.func.id == "getattr"
        and len(call.args) >= 2
        and isinstance(call.args[1], ast.Constant)
        and call.args[1].value == "is_admin"
    )


def _is_bare_file_lookup(call: ast.Call) -> bool:
    func = call.func
    return (isinstance(func, ast.Name) and func.id == "get_file_by_uuid") or (
        isinstance(func, ast.Attribute) and func.attr == "get_file_by_uuid"
    )


def _is_bypass_shaped(node: ast.AST, in_api: bool) -> bool:
    if isinstance(node, ast.Attribute):
        return node.attr == "is_admin" and isinstance(node.ctx, ast.Load)
    if not isinstance(node, ast.Call):
        return False
    return (
        any(kw.arg in _FLAG_KWARGS for kw in node.keywords)
        or _is_getattr_of_flag(node)
        or (in_api and _is_bare_file_lookup(node))
    )


def scan_source(source: str, rel_path: str) -> set[str]:
    """Return the ``"<path>::<function>"`` keys of every bypass-shaped site in ``source``."""
    tree = ast.parse(source)
    enclosing = _enclosing_function_names(tree)
    in_api = rel_path.startswith("api/")
    return {
        f"{rel_path}::{enclosing.get(id(node), '<module>')}"
        for node in ast.walk(tree)
        if _is_bypass_shaped(node, in_api)
    }


def scan_tree() -> set[str]:
    return set(cached_scan(f"{__name__}.scan_tree", lambda: sorted(_sweep_tree())))


def _sweep_tree() -> set[str]:
    found: set[str] = set()
    for sub in _SCANNED_DIRS:
        for path in sorted((_APP_ROOT / sub).rglob("*.py")):
            rel = path.relative_to(_APP_ROOT).as_posix()
            if rel in _EXCLUDED_FILES:
                continue
            found |= scan_source(path.read_text(), rel)
    return found


#: ``key -> reason``. Classes: P = platform operation, Q = quarantine review, N = not the
#: platform-admin flag at all (an unrelated field that happens to share the name).
ALLOWLIST: dict[str, str] = {
    "services/access/support_access_lifecycle.py::_refuse_if_not_independent": (
        "P: decides who may approve a request for platform staff (a platform admin must not "
        "approve another platform admin's request, decision D2); a role check on the approver, "
        "never a content decision"
    ),
    "services/access/support_access_service.py::resolve_active_grant": (
        "P: a grant is usable only while its grantee still holds the platform role, so a "
        "demoted admin's grant dies with the role; it narrows access, it never widens it"
    ),
    "api/endpoints/takedown/admin_quarantine.py::quarantine_media_file": (
        "P: abuse/DMCA takedown is an admin-gated platform operation; it flips a quarantine "
        "flag on the named file and returns no tenant content (plan 3.3)"
    ),
    "api/endpoints/takedown/admin_quarantine.py::release_media_file": (
        "P: the inverse of the takedown above, same admin gate, state change only, no content "
        "returned"
    ),
    "api/endpoints/takedown/admin_quarantine.py::remove_media_file": (
        "P: the end of an upheld takedown, same admin gate as the takedown above; the service "
        "refuses without an upheld notice link and while another hold covers the file, and the "
        "response is counts and link uuids only, no tenant content"
    ),
    "api/endpoints/auth/admin_group_mappings.py::_ldap_claims_for": (
        "N: reads the is_admin field of an LDAP probe result; not the User flag and not a "
        "content decision"
    ),
    "api/endpoints/llm/llm_config_helpers.py::assert_provider_allowed": (
        "P: only an administrator may configure or test a provider whose spec says "
        "requires_admin (Vertex signs with the server's own credentials); it refuses a "
        "non-admin and loads and returns no row"
    ),
    "api/endpoints/files/media_delivery.py::get_thumbnail": (
        "Q: is_unavailable runs before the public-file branch, after "
        "bypass.allows on the loaded row; only what that reaches may see a taken-down file"
    ),
    "api/endpoints/files/bulk_actions.py::bulk_file_action": (
        "P: the per-file handlers skip the retry ceiling and allow force for admins after the "
        "chokepoint passed with ctx.bypass"
    ),
    "api/endpoints/files/management.py::force_delete_file": (
        "P: the route's admin precondition (force delete is a platform operation); the file is "
        "also resolved through get_deletable_file(bypass=)"
    ),
    "api/endpoints/files/detail_response.py::get_media_file_detail": (
        "P: decides only whether the file's hold badge carries the PLATFORM hold uuids, which "
        "an instance administrator placed; display only, after get_media_file_by_uuid(bypass=) "
        "resolved the file in the caller's tenant scope"
    ),
    "api/endpoints/media_collections/media_collections_access.py::_collection_held": (
        "P: whether a collection's hold badge carries the platform hold uuids; display only, "
        "the collection was already authorized by the caller's collection permission check"
    ),
    "api/endpoints/media_collections/media_collections_access.py::_hold_refusal": (
        "P: whether the 409 for a held collection carries the platform hold uuids; display "
        "only, it refuses a change and never grants one"
    ),
    "api/endpoints/files/management.py::recover_stuck_files_bulk": (
        "P: admin-gated bulk stuck-file recovery (plan 3.3); repairs pipeline state and "
        "returns counts, no tenant content"
    ),
    "api/endpoints/files/reprocess.py::process_file_reprocess": (
        "P: admins skip the retry ceiling, evaluated after "
        "get_file_by_uuid_with_permission(bypass=) passed"
    ),
    "api/endpoints/search/search_helpers.py::_source_counts": (
        "Q: quarantine visibility of per-source counts inside the caller's own tenant filter; "
        "argument is ctx.bypass.user_is_admin"
    ),
    "api/endpoints/search/search.py::get_search_facets": (
        "Q: quarantine visibility of facet counts inside the caller's own tenant filter; "
        "argument is ctx.bypass.user_is_admin"
    ),
    "api/endpoints/search/search_index_health.py::get_index_health": (
        "P: instance index health; non-admins get doc counts scoped to themselves, admins the "
        "platform totals (counts, no content)"
    ),
    "api/endpoints/search/search.py::search_match_count": (
        "Q: quarantine visibility of a count inside the caller's own tenant filter; argument "
        "is ctx.bypass.user_is_admin"
    ),
    "api/endpoints/search/search.py::search_suggestions": (
        "Q: quarantine visibility of suggestions inside the caller's own tenant filter; "
        "argument is ctx.bypass.user_is_admin"
    ),
    "api/endpoints/jobs/tasks_file_repair.py::retry_file_processing": (
        "P: admins skip the retry ceiling, evaluated after the chokepoint passed with "
        "ctx.bypass and min_permission=editor"
    ),
    "services/auth/directory_sync_service.py::_reconcile": (
        "N: passes legacy_admin from an LDAP probe result to the group-mapping resolver; not "
        "the User flag"
    ),
    "services/auth/idp_login_sync.py::sync_ldap_user_to_db": (
        "N: reads the admin field of an LDAP login assertion to provision the account and pass "
        "legacy_admin to the group-mapping resolver; not a tenant-gate bypass"
    ),
    "services/auth/idp_login_sync.py::sync_oidc_user_to_db": (
        "N: reads the admin field of an OIDC login assertion to provision the account and pass "
        "legacy_admin to the group-mapping resolver; not a tenant-gate bypass"
    ),
    "services/auth/idp_login_sync.py::sync_proxy_user_to_db": (
        "N: reads the admin field of a proxy login assertion to provision the account and pass "
        "legacy_admin to the group-mapping resolver; not a tenant-gate bypass"
    ),
    "services/takedown/takedown_predicates.py::is_review_admin": (
        "Q: defines who may review quarantined content (the Q class itself); never consulted "
        "for tenant scope"
    ),
}


def test_every_bypass_shaped_site_is_allowlisted_with_a_reason():
    unexplained = sorted(scan_tree() - set(ALLOWLIST))
    assert not unexplained, (
        "These sites read the platform-admin flag (or look a file up with no tenant gate). "
        "Decide the row's tenant and call ctx.bypass.allows(...) AFTER loading it, or add an "
        "ALLOWLIST entry classed P (platform operation) or Q (quarantine review) with a "
        "reason:\n  " + "\n  ".join(unexplained)
    )


def test_no_allowlist_entry_is_stale():
    stale = sorted(set(ALLOWLIST) - scan_tree())
    assert not stale, "Delete these ALLOWLIST entries; the site is gone:\n  " + "\n  ".join(stale)


def test_every_allowlist_entry_is_classed_and_explained():
    bad = [
        key
        for key, reason in ALLOWLIST.items()
        if not (reason.startswith(("P:", "Q:", "N:")) and len(reason) > 20)
    ]
    assert not bad, "Reasons must start with 'P:', 'Q:' or 'N:' and say why:\n  " + "\n  ".join(bad)


def test_the_scan_is_not_vacuous():
    """A scanner that matches nothing reports a clean tree; prove it can see the app."""
    assert len(scan_tree() | set(ALLOWLIST)) > 20


# ---------------------------------------------------------------------------
# The scanner itself: one must-fire and one must-stay-clean case per shape
# ---------------------------------------------------------------------------


def test_scanner_fires_on_an_attribute_read():
    src = "def handler(current_user):\n    if current_user.is_admin:\n        return 1\n"
    assert scan_source(src, "api/x.py") == {"api/x.py::handler"}


def test_scanner_fires_on_the_flag_keyword_arguments():
    src = "def h(u):\n    return f(1, is_admin=u)\n\ndef g(u):\n    return f(1, allow_admin=u)\n"
    assert scan_source(src, "services/x.py") == {"services/x.py::h", "services/x.py::g"}


def test_scanner_fires_on_getattr_of_the_flag():
    src = "def h(u):\n    return bool(getattr(u, 'is_admin', False))\n"
    assert scan_source(src, "api/x.py") == {"api/x.py::h"}


def test_scanner_fires_on_a_bare_file_lookup_only_in_api():
    src = "def h(db):\n    return get_file_by_uuid(db, 'x')\n"
    assert scan_source(src, "api/x.py") == {"api/x.py::h"}
    assert scan_source(src, "tasks/x.py") == set()


def test_scanner_stays_clean_on_the_bypass_api():
    src = (
        "def h(ctx, row):\n"
        "    if ctx.bypass.allows(org_id=row.organization_id, owner_id=row.user_id,\n"
        "                         need='read', resource_type='x', resource_uuid='u'):\n"
        "        return ctx.bypass.sees_all_in_scope or ctx.bypass.user_is_admin\n"
    )
    assert scan_source(src, "api/x.py") == set()


def test_scanner_ignores_a_store_to_a_field_named_is_admin():
    src = "def h(probe):\n    probe.is_admin = True\n"
    assert scan_source(src, "api/x.py") == set()
