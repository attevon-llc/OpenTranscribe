"""A file the caller may not open must look missing on every file route (issue #1213).

Owner decision 2026-12-05: 404 with the body of a nonexistent uuid, never 403, so a route is
no existence oracle. The rule lives in ``get_file_by_uuid_with_permission`` and defaults to
on, so a new route that resolves a caller-supplied file id through it (or through
``files.crud.get_media_file_by_uuid``) is concealed without doing anything. This guard keeps
it that way, statically:

1. both helpers default ``conceal_inaccessible`` to True;
2. no call under ``app/api`` opts out with ``conceal_inaccessible=False`` unless listed;
3. no route module resolves a file with the bare ``get_file_by_uuid`` (no permission check at
   all) unless listed, with the reason it is safe.

Each allowlist entry carries a reason; a stale entry fails the run.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

API_DIR = Path(__file__).resolve().parents[3] / "app" / "api"

#: ``"<path under app/api>::<function>"`` -> why this call may stay unconcealed.
CONCEAL_OPT_OUTS: dict[str, str] = {}

#: The one place the flag may be forwarded as a variable: the route-level wrapper itself.
FORWARDERS = {"endpoints/files/crud.py::get_media_file_by_uuid"}

#: Bare ``get_file_by_uuid`` callers (no permission check), keyed like the above.
BARE_LOOKUPS: dict[str, str] = {
    "endpoints/takedown/admin_quarantine.py::quarantine_media_file": (
        "platform-admin takedown route: the admin acts on any file and must see the true state"
    ),
    "endpoints/takedown/admin_quarantine.py::release_media_file": (
        "platform-admin takedown route: the admin acts on any file and must see the true state"
    ),
    "endpoints/takedown/admin_quarantine.py::remove_media_file": (
        "platform-admin takedown route: the admin acts on any file and must see the true state"
    ),
    "endpoints/files/media_delivery.py::get_thumbnail": (
        "runs its own gate right after (takedown, public, owner or share, tenant), "
        "every refusal a 404 'File not found'"
    ),
}

HELPERS = {"get_file_by_uuid_with_permission", "get_media_file_by_uuid"}


def _calls(name_set: set[str]):
    """Yield ``(key, call)`` for every call to one of ``name_set`` under app/api."""
    for path in sorted(API_DIR.rglob("*.py")):
        tree = ast.parse(path.read_text())
        rel = path.relative_to(API_DIR).as_posix()
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(fn):
                if not isinstance(node, ast.Call):
                    continue
                callee = node.func
                name = callee.id if isinstance(callee, ast.Name) else getattr(callee, "attr", "")
                if name in name_set:
                    yield f"{rel}::{fn.name}", node


def test_the_helpers_conceal_by_default():
    from app.api.endpoints.files.crud import get_media_file_by_uuid
    from app.services.access.uuid_helpers import get_file_by_uuid_with_permission

    for helper in (get_file_by_uuid_with_permission, get_media_file_by_uuid):
        param = inspect.signature(helper).parameters["conceal_inaccessible"]
        assert param.default is True, helper.__name__


def test_no_route_opts_out_of_concealment_unlisted():
    seen = set()
    offenders = []
    for key, call in _calls(HELPERS):
        for kw in call.keywords:
            if key in FORWARDERS:
                continue
            if kw.arg == "conceal_inaccessible" and not (
                isinstance(kw.value, ast.Constant) and kw.value.value is True
            ):
                seen.add(key)
                if key not in CONCEAL_OPT_OUTS:
                    offenders.append(key)
    assert not offenders, f"unlisted conceal_inaccessible opt-out: {offenders}"
    assert set(CONCEAL_OPT_OUTS) <= seen, f"stale: {set(CONCEAL_OPT_OUTS) - seen}"


def test_no_route_resolves_a_file_without_a_permission_check_unlisted():
    seen = {key for key, _ in _calls({"get_file_by_uuid"})}
    unlisted = seen - set(BARE_LOOKUPS)
    assert not unlisted, f"bare get_file_by_uuid in a route, unlisted: {sorted(unlisted)}"
    assert set(BARE_LOOKUPS) <= seen, f"stale: {sorted(set(BARE_LOOKUPS) - seen)}"


def test_the_walk_sees_the_routes():
    keys = {key for key, _ in _calls(HELPERS)}
    assert len(keys) > 20
