"""Only ``hold_guard`` may ask whether a file is held (#1276).

``media_file.legal_hold`` is the PLATFORM's hold. An organization hold is a different table, so
a code path that still reads ``legal_hold`` to decide "may I destroy this" quietly ignores every
organization hold: that is how eleven guards had to be found and replaced. This gate AST-scans
``app/`` for any attribute access named ``legal_hold`` and requires each to be in the module that
answers the question (``services/hold_guard``) or in the platform takedown flow that SETS the
platform flag, with a written reason. A stale entry (the site is gone) fails the run.

Self-tested: the scanner must fire on a destroy-path read and stay clean on an allowlisted one,
or an empty result is indistinguishable from a clean tree.
"""

from __future__ import annotations

import ast
from pathlib import Path

from tests.unit.tooling._app_scan import all_sites
from tests.unit.tooling._app_scan import is_allowed

_APP_ROOT = Path(__file__).resolve().parents[3] / "app"

_PLATFORM_TAKEDOWN = (
    "The platform takedown flow: it sets, clears and reports the platform's own flag (and "
    "the origin trigger keys on it). It decides nothing about destroying a file."
)
_PLATFORM_REMOVAL = (
    "The removal of an upheld takedown lifts the takedown's OWN platform flag so the destroy can "
    "run, and puts it back when the destroy fails. Every OTHER hold is asked of hold_guard and "
    "refuses the removal; the destroy itself still asks hold_guard (purge_media_file)."
)
_ORG_TAKEDOWN = (
    "The organization takedown route: it reports the platform flag of a file the organization "
    "took down, and tells an organization admin which authority holds it. Not a destroy path."
)

#: ``"<path under app/>"`` (the whole module) or ``"<path>::<function>"`` -> reason.
ALLOWED: dict[str, str] = {
    "services/holds/hold_guard.py": "The module that answers 'is this file held' reads the flag by definition.",
    "services/holds/hold_guard_queries.py": "The guard's statements: the flag and the hold rows it answers from.",
    "services/takedown/takedown_service.py::quarantine_file": _PLATFORM_TAKEDOWN,
    "services/takedown/takedown_service.py::release_file": _PLATFORM_TAKEDOWN,
    "services/takedown/takedown_authority.py::current_origin": _PLATFORM_TAKEDOWN,
    "services/takedown/takedown_authority.py::origin_after_release": _PLATFORM_TAKEDOWN,
    "api/endpoints/takedown/admin_quarantine.py::list_quarantined_files": _PLATFORM_TAKEDOWN,
    "services/files/admin_file_queries.py::takedown_review_pred": (
        "The review queues' shared filter (platform list and organization list): with "
        "include_legal_holds it lists files under the platform flag for review, the predicate "
        "the partial review index is built on. It decides nothing about destroying a file."
    ),
    "services/takedown/takedown_removal.py::remove_file": _PLATFORM_REMOVAL,
    "services/takedown/takedown_removal.py::_restore_hold": _PLATFORM_REMOVAL,
    "api/endpoints/takedown/admin_quarantine.py::quarantine_media_file": _PLATFORM_TAKEDOWN,
    "api/endpoints/takedown/admin_quarantine.py::release_media_file": _PLATFORM_TAKEDOWN,
    "api/endpoints/takedown/org_admin_takedown.py::list_org_quarantined_files": _ORG_TAKEDOWN,
    "schemas/admin.py::from_action": (
        "The quarantine/release response built for both takedown routes (platform and "
        "organization): it REPORTS the platform flag of the file just acted on. Not a destroy "
        "path."
    ),
    "api/endpoints/takedown/org_admin_takedown.py::release_org_file": _ORG_TAKEDOWN,
}


def scan(source: str, relpath: str) -> list[str]:
    """``"<relpath>::<function>"`` for every ``.legal_hold`` access in ``source``."""
    tree = ast.parse(source)
    found: list[str] = []

    def visit(node: ast.AST, current: str) -> None:
        for child in ast.iter_child_nodes(node):
            inner = (
                child.name if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) else current
            )
            if isinstance(child, ast.Attribute) and child.attr == "legal_hold":
                found.append(f"{relpath}::{inner}")
            visit(child, inner)

    visit(tree, "<module>")
    return found


def test_nothing_outside_the_guard_and_the_takedown_flow_reads_the_platform_flag():
    offenders = sorted(s for s in all_sites(scan) if not is_allowed(s, ALLOWED))
    assert not offenders, (
        "These sites read `.legal_hold` directly, which ignores organization holds. Ask "
        "services/hold_guard (hold_state, held_pred, not_held_pred, is_held) instead, or "
        "allowlist them with a reason if they only SET or REPORT the platform flag:\n  "
        + "\n  ".join(offenders)
    )


def test_every_allowlist_entry_still_matches_a_site():
    sites = all_sites(scan)
    stale = sorted(
        key for key in ALLOWED if not any(s == key or s.split("::", 1)[0] == key for s in sites)
    )
    assert not stale, f"stale allowlist entries (the site is gone, delete the line): {stale}"


def test_scanner_fires_on_a_destroy_path_read():
    src = "def sweep(file):\n    if file.legal_hold:\n        return\n    purge(file)\n"
    assert scan(src, "tasks/sweep.py") == ["tasks/sweep.py::sweep"]
    assert not is_allowed("tasks/sweep.py::sweep", ALLOWED)


def test_scanner_fires_on_a_query_predicate_read():
    src = "def q(db):\n    return db.query(MediaFile).filter(MediaFile.legal_hold.is_(False))\n"
    assert scan(src, "tasks/q.py") == ["tasks/q.py::q"]


def test_scanner_stays_clean_on_a_name_that_only_contains_the_word():
    src = (
        "legal_hold = 1\n"
        "def f(x):\n    return x.legal_hold_placed, x.clear_legal_hold, x.legal_holds_skipped\n"
    )
    assert scan(src, "x.py") == []


def test_an_allowlisted_site_and_a_whole_module_entry_both_count_as_allowed():
    assert is_allowed("services/takedown/takedown_service.py::release_file", ALLOWED)
    assert is_allowed("services/holds/hold_guard.py::anything_at_all", ALLOWED)
    assert not is_allowed("services/takedown/takedown_service.py::some_new_function", ALLOWED)
