"""The platform-staff bypass of ``require_capability`` reads the REQUEST's session.

It used to open its own ``SessionLocal()`` inside the dependency, a second connection beside the
one ``get_db`` hands the route (and one that could not see the request's uncommitted rows).
"""

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from typing import cast

import pytest
from fastapi import Depends
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.capability_dependency import require_capability
from app.core.capabilities import COMMUNITY_CAPABILITIES
from app.core.capabilities import reset_capability_resolver
from app.core.capabilities import set_capability_resolver
from app.core.exceptions import ResourceNotFoundError
from app.db import base
from app.db.base import get_db


@pytest.fixture(autouse=True)
def _all_denied() -> Iterator[None]:
    set_capability_resolver(lambda _req: dict.fromkeys(COMMUNITY_CAPABILITIES, False))
    yield
    reset_capability_resolver()


@pytest.fixture
def no_private_session(monkeypatch) -> None:
    def refuse() -> None:
        raise AssertionError("the dependency opened a session of its own")

    monkeypatch.setattr(base, "SessionLocal", refuse)


def test_the_bypass_check_receives_the_session_it_was_given(monkeypatch, no_private_session):
    seen: list[object] = []

    def staff(_request, db):
        seen.append(db)
        return SimpleNamespace(is_active=True, is_superuser=True)

    monkeypatch.setattr("app.api.endpoints.auth.get_optional_current_user", staff)
    request_session = object()

    dep = require_capability("billing")
    assert dep(cast(Any, object()), cast(Any, request_session)) is None
    assert seen == [request_session]


def test_a_route_shares_one_get_db_session_with_the_dependency(monkeypatch, no_private_session):
    sessions: list[object] = []

    def fake_get_db() -> Iterator[object]:
        sessions.append(db := object())
        yield db

    seen: list[object] = []

    def staff(_request, db):
        seen.append(db)
        return SimpleNamespace(is_active=True, is_superuser=True)

    monkeypatch.setattr("app.api.endpoints.auth.get_optional_current_user", staff)
    app = FastAPI(dependencies=[Depends(require_capability("billing"))])

    @app.get("/probe")
    def probe(db: Any = Depends(get_db)) -> dict[str, bool]:
        seen.append(db)
        return {"ok": True}

    app.dependency_overrides[get_db] = fake_get_db
    assert TestClient(app).get("/probe").json() == {"ok": True}
    assert len(sessions) == 1
    assert seen == [sessions[0], sessions[0]]


def test_a_non_staff_caller_still_gets_404(monkeypatch, no_private_session):
    monkeypatch.setattr(
        "app.api.endpoints.auth.get_optional_current_user",
        lambda _request, _db: SimpleNamespace(is_active=True, is_superuser=False),
    )
    dep = require_capability("billing")
    with pytest.raises(ResourceNotFoundError):
        dep(cast(Any, object()), cast(Any, object()))
