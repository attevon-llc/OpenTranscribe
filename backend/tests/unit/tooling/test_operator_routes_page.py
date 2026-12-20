"""The operator routes page names every API-only route and only routes that exist.

``NO_FRONTEND_CALLER`` in ``test_route_has_a_caller.py`` declares each route the SPA never calls:
class B (operator or integration API of this build) and class M (served only where the
organizations capability is on) must be named on ``api-operator-routes.md``; class C (dead, deleted
by a later change) must not be. Every route the page names must exist in ``backend/openapi.json``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from tests.unit.startup.test_route_has_a_caller import NO_FRONTEND_CALLER

REPO_ROOT = Path(__file__).resolve().parents[4]
PAGE = REPO_ROOT / "docs-site" / "docs" / "configuration" / "api-operator-routes.md"
OPENAPI = REPO_ROOT / "backend" / "openapi.json"

_ROUTE = re.compile(r"`(/(?:api|scim)/[^`\s]*)`")


def _page_routes() -> set[str]:
    assert PAGE.is_file(), f"{PAGE.relative_to(REPO_ROOT)} does not exist"
    return set(_ROUTE.findall(PAGE.read_text(encoding="utf-8")))


def _openapi_path(route: str) -> str:
    """FastAPI's ``{name:path}`` converter is ``{name}`` in the OpenAPI document."""
    return re.sub(r"\{(\w+):path\}", r"{\1}", route)


def _declared(*classes: str) -> list[str]:
    prefixes = tuple(f"{c}:" for c in classes)
    return sorted(_openapi_path(k) for k, v in NO_FRONTEND_CALLER.items() if v.startswith(prefixes))


def test_every_api_only_route_is_named_on_the_page() -> None:
    declared = _declared("B", "M")
    assert declared, "no B or M declarations found in NO_FRONTEND_CALLER"
    missing = sorted(set(declared) - _page_routes())
    assert not missing, f"api-operator-routes.md does not name: {missing}"


def test_every_route_on_the_page_exists_in_the_contract() -> None:
    paths = set(json.loads(OPENAPI.read_text(encoding="utf-8"))["paths"])
    unknown = sorted(r for r in _page_routes() if r.split("?", 1)[0] not in paths)
    assert not unknown, (
        f"api-operator-routes.md names routes that are not in openapi.json: {unknown}"
    )


def test_dead_routes_are_not_documented() -> None:
    documented = sorted(set(_declared("C")) & _page_routes())
    assert not documented, f"dead routes must not be on the page: {documented}"
