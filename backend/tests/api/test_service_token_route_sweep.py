"""Closed by default, proven over the whole route table (issue #1393, design 17.2). Wave run.

Generated from ``app.routes``: a token holding all three scopes and the maximum rate calls
every route and method with fresh UUIDs for path parameters and no body.

(a) ``SERVICE_TOKEN_ROUTES``: authenticated (neither 401 nor 403; 404/422 are expected).
(b) public and optional-auth routes: the same status as the anonymous request.
(c) routes with their own bearer surface (SCIM): 401.
(d) everything else: 403 ``service_token_route_not_permitted``. That includes the nginx
    Flower probe: it resolves the app's own bearer through ``get_current_user``, which refuses
    the token before the body's 401 normalisation runs (nginx denies on 403 as on 401), and
    the routes in ``_AUTHENTICATED_ELSEWHERE``.

A second pass with ``media:submit`` + ``media:read`` expects 403 ``service_token_scope_required``
on the two delete routes. Mutation proof 1 (drop the empty-scope refusal in
``authenticate_service_token``) turns (d) red.
"""

from __future__ import annotations

import re
from typing import Any
from uuid import uuid4

import pytest
from fastapi.routing import APIRoute

from tests.fixtures.service_token_routes import SERVICE_TOKEN_ROUTES
from tests.fixtures.service_tokens import bearer
from tests.fixtures.service_tokens import make_service_account
from tests.fixtures.service_tokens import make_token
from tests.unit.auth.test_route_privilege_tiers import KNOWN_PUBLIC

#: Own bearer surfaces: a service token is simply not their credential (401).
_OWN_BEARER_PREFIXES: dict[str, str] = {
    "/scim/v2": "SCIM authenticates with its own SCIM tokens (require_scim_token)",
}

#: Routes that authenticate the app's bearer without ``get_current_user`` in their dependency
#: tree, so the name-based split below would call them anonymous. Each reaches
#: ``get_current_user`` another way and must refuse a token like any closed route.
_AUTHENTICATED_ELSEWHERE: dict[str, str] = {
    "GET /api/auth/session": "calls get_current_user in its body and re-raises every non-401",
    "POST /api/auth/mfa/setup": "get_user_for_enrollment accepts a session or an MFA half-token",
    "POST /api/auth/mfa/verify-setup": "same enrolment dependency as /mfa/setup",
}

_PARAM = re.compile(r"\{([^}:]+)(?::[^}]*)?\}")


def _names(dependant: Any) -> set[str]:
    out = {getattr(dependant.call, "__name__", "")} if dependant.call else set()
    for sub in dependant.dependencies:
        out |= _names(sub)
    return out


def _routes() -> list[tuple[str, str, set[str]]]:
    from app.main import app

    out = []
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        names = _names(route.dependant)
        for method in sorted(route.methods or ()):
            if method not in {"HEAD", "OPTIONS"}:
                out.append((method, route.path, names))
    return out


def _url(path: str) -> str:
    return _PARAM.sub(lambda _m: str(uuid4()), path)


def _classify(method: str, path: str, names: set[str]) -> str:
    label = f"{method} {path}"
    if label in SERVICE_TOKEN_ROUTES:
        return "opened"
    if any(path.startswith(prefix) for prefix in _OWN_BEARER_PREFIXES):
        return "own_bearer"
    if label in _AUTHENTICATED_ELSEWHERE:
        return "closed"
    if path in KNOWN_PUBLIC or "get_current_user" not in names:
        return "anonymous"
    return "closed"


@pytest.fixture
def every_capability_on():
    """Every capability granted, so no route hides behind a capability 404.

    With one off (``organizations``, ``org.takedown``, ``org.legal_hold``, ``org.defaults``
    are off in the community edition) its router answers 404 to everyone before any
    credential is read, and the sweep would prove nothing about tokens there. Same resolver
    seam as ``api/conftest.py::organizations_capability_on``.
    """
    from app.core.capabilities import COMMUNITY_CAPABILITIES
    from app.core.capabilities import reset_capability_resolver
    from app.core.capabilities import set_capability_resolver

    set_capability_resolver(lambda _request: dict.fromkeys(COMMUNITY_CAPABILITIES, True))
    try:
        yield
    finally:
        reset_capability_resolver()


@pytest.fixture
def full_token(db_session) -> str:
    account = make_service_account(db_session)
    _row, raw = make_token(db_session, account)
    return raw


def test_the_sweep_covers_every_class(full_token):
    classes = {_classify(m, p, n) for m, p, n in _routes()}
    assert classes == {"opened", "own_bearer", "anonymous", "closed"}


def test_every_route_answers_a_service_token_as_its_class_requires(
    client, full_token, every_capability_on
):
    failures: list[str] = []
    for method, path, names in _routes():
        url = _url(path)
        kind = _classify(method, path, names)
        response = client.request(method, url, headers=bearer(full_token))
        if kind == "opened":
            ok = response.status_code not in (401, 403)
        elif kind == "own_bearer":
            ok = response.status_code == 401
        elif kind == "anonymous":
            ok = response.status_code == client.request(method, url).status_code
        else:
            ok = (
                response.status_code == 403
                and isinstance(response.json().get("detail"), dict)
                and response.json()["detail"].get("code") == "service_token_route_not_permitted"
            )
        if not ok:
            failures.append(f"{kind:10} {method} {path} -> {response.status_code}")
    assert failures == [], "\n".join(failures)


def test_a_token_without_media_delete_cannot_delete(client, db_session):
    account = make_service_account(db_session)
    _row, raw = make_token(db_session, account, scopes=("media:submit", "media:read"))
    delete_routes = [
        label for label, scope in SERVICE_TOKEN_ROUTES.items() if scope == "media:delete"
    ]
    assert len(delete_routes) == 2
    for label in delete_routes:
        method, path = label.split(" ", 1)
        response = client.request(method, _url(path), headers=bearer(raw))
        assert response.status_code == 403, label
        assert response.json()["detail"]["code"] == "service_token_scope_required"
