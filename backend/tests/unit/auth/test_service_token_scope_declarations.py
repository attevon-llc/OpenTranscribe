"""Service-token scopes are declared consistently and only where the route table says (#1393).

A service token becomes a principal only through ``get_current_user`` with the scopes FastAPI
collected from every ``Security(..., scopes=[...])`` on the path to it (``SecurityScopes``).
Walking each route's real dependency tree (no database), this asserts:

(a) per route, every ``get_current_user`` occurrence carries the same scope set: a route whose
    auth paths disagree resolves the dependency twice and refuses tokens on the scopeless one;
(b) the routes with a non-empty set are exactly ``SERVICE_TOKEN_ROUTES``, with that scope;
(c) every declared scope is a known one.

A synthetic app proves the walker reports each of those, so an empty result means clean.
"""

from __future__ import annotations

from typing import Annotated
from typing import Any

from fastapi import Depends
from fastapi import FastAPI
from fastapi import Security
from fastapi.routing import APIRoute
from fastapi.security import SecurityScopes

from app.core.service_scopes import SERVICE_TOKEN_SCOPES
from tests.fixtures.service_token_routes import SERVICE_TOKEN_ROUTES


def _scope_sets(dependant: Any, target: Any, found: list[frozenset[str]]) -> None:
    if dependant.call is target:
        found.append(frozenset(dependant.oauth_scopes or ()))
    for sub in dependant.dependencies:
        _scope_sets(sub, target, found)


def _walk(app: FastAPI, target: Any) -> dict[str, list[frozenset[str]]]:
    """``"METHOD path" -> [scope set at each occurrence of target]`` for routes reaching it."""
    out: dict[str, list[frozenset[str]]] = {}
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        found: list[frozenset[str]] = []
        _scope_sets(route.dependant, target, found)
        if not found:
            continue
        for method in sorted(route.methods or ()):
            if method not in {"HEAD", "OPTIONS"}:
                out[f"{method} {route.path}"] = found
    return out


def _inconsistent(walked: dict[str, list[frozenset[str]]]) -> list[str]:
    return sorted(label for label, sets in walked.items() if len(set(sets)) > 1)


def _opened(walked: dict[str, list[frozenset[str]]]) -> dict[str, frozenset[str]]:
    return {label: sets[0] for label, sets in walked.items() if sets[0] and len(set(sets)) == 1}


# ----------------------------------------------------------------------- the live app


def _live() -> dict[str, list[frozenset[str]]]:
    from app.api.endpoints.auth.dependencies import get_current_user
    from app.main import app

    return _walk(app, get_current_user)


def test_the_walker_sees_the_authenticated_routes():
    assert len(_live()) > 100, "dependency introspection found almost nothing; it is broken"


def test_every_route_declares_one_consistent_scope_set():
    offenders = _inconsistent(_live())
    assert offenders == [], (
        "these routes reach get_current_user with different scope sets; declare the same "
        f"Security(..., scopes=[...]) on every auth path: {offenders}"
    )


def test_the_opened_routes_are_exactly_the_route_table():
    opened = {label: sorted(s) for label, s in _opened(_live()).items()}
    expected = {label: [scope] for label, scope in SERVICE_TOKEN_ROUTES.items()}
    assert opened == expected


def test_every_declared_scope_is_known():
    declared = {scope for sets in _live().values() for s in sets for scope in s}
    assert declared <= set(SERVICE_TOKEN_SCOPES)
    assert set(SERVICE_TOKEN_ROUTES.values()) <= set(SERVICE_TOKEN_SCOPES)


# -------------------------------------------------------------- self-test of the walker


# Module level: under ``from __future__ import annotations`` FastAPI resolves the string
# annotations against the function's globals, so these cannot be closures.
def _synthetic_base(security_scopes: SecurityScopes) -> str:
    return "user"


def _synthetic_active(user: Annotated[str, Depends(_synthetic_base)]) -> str:
    return user


def _consistent(
    a: Annotated[str, Security(_synthetic_active, scopes=["media:read"])],
    b: Annotated[str, Security(_synthetic_base, scopes=["media:read"])],
) -> None:
    return None


def _mixed(
    a: Annotated[str, Security(_synthetic_active, scopes=["media:read"])],
    b: Annotated[str, Depends(_synthetic_base)],
) -> None:
    return None


def _plain(a: Annotated[str, Depends(_synthetic_active)]) -> None:
    return None


def _synthetic() -> FastAPI:
    app = FastAPI()
    app.get("/consistent")(_consistent)
    app.get("/inconsistent")(_mixed)
    app.get("/plain")(_plain)
    return app


def test_the_walker_reports_each_shape_on_a_synthetic_app():
    walked = _walk(_synthetic(), _synthetic_base)
    assert set(walked) == {"GET /consistent", "GET /inconsistent", "GET /plain"}
    assert _inconsistent(walked) == ["GET /inconsistent"]
    assert _opened(walked) == {"GET /consistent": frozenset({"media:read"})}
