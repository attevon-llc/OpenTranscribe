"""An ``otst_`` token never reaches the external-verifier seam or a session path (#1393).

Three sites hand a raw bearer string to registered external verifiers. Each must recognise a
service token first, or a cloud edition's verifier would receive the secret. Pure: the seam
and the resolver are replaced with recorders; nothing touches a database.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.security import SecurityScopes

import app.api.websockets.handshake as handshake_websockets
from app.api.endpoints.auth import dependencies
from app.api.endpoints.auth import lifecycle_gates
from app.auth import provider_registry

_TOKEN = "otst_" + "0" * 32 + "_" + "s" * 43


def _request(
    *, headers: dict[str, str] | None = None, cookies: dict[str, str] | None = None
) -> Any:
    return SimpleNamespace(
        scope={"route": SimpleNamespace(path="/api/files/{file_uuid}")},
        url=SimpleNamespace(path="/api/files/x"),
        client=None,
        headers=headers or {},
        cookies=cookies or {},
        state=SimpleNamespace(),
    )


_NO_DB: Any = None


@pytest.fixture
def seams(monkeypatch):
    calls: dict[str, list[Any]] = {"external": [], "resolver": [], "verify_external": []}

    def external(request, token, db):
        calls["external"].append(token)
        return

    def resolver(request, db, raw, scopes):
        calls["resolver"].append((raw, scopes))
        return SimpleNamespace(id=1)

    monkeypatch.setattr(dependencies, "_authenticate_external_token", external)
    monkeypatch.setattr(dependencies, "authenticate_service_token", resolver)
    monkeypatch.setattr(dependencies, "end_read_transaction", lambda db, user: None)
    monkeypatch.setattr(provider_registry, "has_verifiers", lambda: True)
    monkeypatch.setattr(
        provider_registry,
        "verify_external_token",
        lambda token, request: calls["verify_external"].append(token),
    )
    return calls


def test_a_header_token_goes_to_the_resolver_with_the_route_scopes(seams):
    user = dependencies.get_current_user(
        request=_request(),
        token=_TOKEN,
        db=_NO_DB,
        security_scopes=SecurityScopes(scopes=["media:read"]),
    )
    assert user.id == 1
    assert seams["resolver"] == [(_TOKEN, ["media:read"])]
    assert seams["external"] == []


def test_a_direct_call_without_scopes_hands_the_resolver_an_empty_list(seams):
    dependencies.get_current_user(request=_request(), token=_TOKEN, db=_NO_DB)
    assert seams["resolver"] == [(_TOKEN, [])]


def test_a_service_token_in_the_cookie_is_401_and_never_offered_anywhere(seams):
    with pytest.raises(HTTPException) as caught:
        dependencies.get_current_user(
            request=_request(cookies={"access_token": _TOKEN}),
            token=None,
            db=_NO_DB,
        )
    assert caught.value.status_code == 401
    assert seams["external"] == []
    assert seams["resolver"] == []


def test_optional_auth_treats_a_service_token_as_anonymous(seams):
    got = dependencies.get_optional_current_user(
        request=_request(headers={"Authorization": f"Bearer {_TOKEN}"}),
        db=_NO_DB,
    )
    assert got is None
    assert seams["verify_external"] == []


def test_the_websocket_handshake_refuses_a_service_token(seams):
    assert handshake_websockets._try_authenticate_token(_TOKEN, _NO_DB, _request()) is None
    assert seams["verify_external"] == []


def test_banner_and_password_gates_exempt_a_service_account(monkeypatch):
    monkeypatch.setattr(
        lifecycle_gates, "_banner_requirement", lambda db: (True, None), raising=True
    )
    service: Any = SimpleNamespace(
        auth_type="service", banner_acknowledged_at=None, must_change_password=True
    )
    person: Any = SimpleNamespace(
        auth_type="local", banner_acknowledged_at=None, must_change_password=True
    )
    request: Any = _request()
    assert lifecycle_gates._banner_refusal_reason(service, request, _NO_DB) is None
    assert lifecycle_gates._password_change_owed(service, request) is False
    assert lifecycle_gates._banner_refusal_reason(person, request, _NO_DB) == "never_acknowledged"
    assert lifecycle_gates._password_change_owed(person, request) is True
