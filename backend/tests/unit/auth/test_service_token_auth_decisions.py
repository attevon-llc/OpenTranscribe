"""The service-token resolver's decisions, with the database and Redis replaced (issue #1393).

Pure: ``service_token_queries`` and ``hit_keyed_limit`` are patched where they are looked up,
and the session is a recorder. The API tests (wave) drive the same paths over HTTP against
Postgres; these pin the order and the refusal shapes cheaply.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

from app.api.endpoints.auth import service_token_auth
from app.auth import service_token_format as fmt
from app.services.accounts import service_token_queries
from app.services.accounts import service_token_service

_UUID = uuid.UUID("0190a5b2-7c1d-7e3f-8a9b-0c1d2e3f4a5b")
_RAW = fmt.build(_UUID, "s" * 43)


class _Db:
    def __init__(self) -> None:
        self.commits = 0

    def commit(self) -> None:
        self.commits += 1


def _token(**over: Any) -> SimpleNamespace:
    base: dict[str, Any] = {
        "id": 7,
        "uuid": _UUID,
        "secret_hash": fmt.digest(_RAW),
        "scopes": ["media:read"],
        "revoked_at": None,
        "expires_at": datetime.now(UTC) + timedelta(days=1),
        "rate_limit_per_minute": 60,
        "max_concurrent_jobs": 1,
    }
    base.update(over)
    return SimpleNamespace(**base)


def _owner(**over: Any) -> SimpleNamespace:
    base: dict[str, Any] = {
        "id": 42,
        "email": "service-x@service-account.invalid",
        "auth_type": "service",
        "is_active": True,
    }
    base.update(over)
    return SimpleNamespace(**base)


def _request() -> Any:
    return SimpleNamespace(
        method="GET",
        scope={"route": SimpleNamespace(path="/api/files/{file_uuid}")},
        url=SimpleNamespace(path="/api/files/x"),
        headers={},
        client=None,
        state=SimpleNamespace(),
    )


@pytest.fixture
def world(monkeypatch):
    state: dict[str, Any] = {
        "row": (_token(), _owner()),
        "limit": None,
        "in_flight": 0,
        "touched": [],
        "audits": [],
        "metrics": [],
    }
    monkeypatch.setattr(service_token_queries, "get_token_with_owner", lambda db, u: state["row"])
    monkeypatch.setattr(
        service_token_queries, "count_in_flight_files", lambda db, oid: state["in_flight"]
    )
    monkeypatch.setattr(
        service_token_queries, "touch_last_used", lambda db, tid: state["touched"].append(tid)
    )
    monkeypatch.setattr(
        service_token_auth,
        "hit_keyed_limit",
        lambda ns, key, n: state["limit"] if ns == "service_token" else None,
    )
    monkeypatch.setattr(
        service_token_auth.audit_logger, "log", lambda **kw: state["audits"].append(kw)
    )
    monkeypatch.setattr(service_token_auth, "record_outcome", state["metrics"].append)
    return state


def _call(scopes: list[str], raw: str = _RAW) -> tuple[Any, _Db, Any]:
    db, request = _Db(), _request()
    session: Any = db
    user = service_token_auth.authenticate_service_token(request, session, raw, scopes)
    return user, db, request


@dataclass
class _Refusal:
    status_code: int
    detail: dict[str, Any]
    headers: dict[str, str]


def _refusal(scopes: list[str], raw: str = _RAW) -> _Refusal:
    with pytest.raises(HTTPException) as caught:
        _call(scopes, raw)
    exc = caught.value
    detail: Any = exc.detail
    return _Refusal(exc.status_code, dict(detail), dict(exc.headers or {}))


def test_a_valid_token_with_the_scope_returns_the_owner_and_stamps_last_used(world):
    user, db, request = _call(["media:read"])
    assert user.id == 42
    assert world["touched"] == [7]
    assert db.commits == 1
    assert request.state.user_id == 42
    assert request.state.service_token_uuid == str(_UUID)
    assert world["metrics"] == ["ok"]


def test_a_route_without_scopes_refuses_every_token(world):
    exc = _refusal([])
    assert exc.status_code == 403
    assert exc.detail["code"] == "service_token_route_not_permitted"
    assert world["touched"] == []
    assert world["audits"][0]["details"]["reason"] == "route_not_permitted"


def test_a_missing_scope_is_403_with_the_rfc6750_header(world):
    exc = _refusal(["media:submit"])
    assert exc.status_code == 403
    assert exc.detail["code"] == "service_token_scope_required"
    assert exc.detail["required_scopes"] == ["media:submit"]
    assert exc.headers == {
        "WWW-Authenticate": 'Bearer error="insufficient_scope", scope="media:submit"'
    }


@pytest.mark.parametrize(
    ("row", "code", "audited"),
    [
        (None, "service_token_invalid", False),
        ((_token(secret_hash="0" * 64), _owner()), "service_token_invalid", True),
        ((_token(revoked_at=datetime.now(UTC)), _owner()), "service_token_revoked", True),
        (
            (_token(expires_at=datetime.now(UTC) - timedelta(seconds=1)), _owner()),
            "service_token_expired",
            True,
        ),
        ((_token(), _owner(is_active=False)), "service_token_owner_inactive", True),
        ((_token(), _owner(auth_type="local")), "service_token_owner_inactive", True),
    ],
)
def test_each_authentication_failure_is_a_401(world, row, code, audited):
    world["row"] = row
    exc = _refusal(["media:read"])
    assert exc.status_code == 401
    assert exc.detail["code"] == code
    assert exc.headers == {"WWW-Authenticate": 'Bearer error="invalid_token"'}
    assert bool(world["audits"]) is audited
    assert world["touched"] == []


def test_a_malformed_token_never_reaches_the_database(world, monkeypatch):
    def boom(db, u):
        raise AssertionError("a malformed token must not be looked up")

    monkeypatch.setattr(service_token_queries, "get_token_with_owner", boom)
    assert _refusal(["media:read"], raw="otst_nope").detail["code"] == "service_token_invalid"


def test_the_rate_limit_answers_429_with_retry_after_before_the_scope_check(world):
    world["limit"] = 17
    exc = _refusal([])
    assert exc.status_code == 429
    assert exc.detail["code"] == "service_token_rate_limited"
    assert exc.headers["Retry-After"] == "17"


def test_the_concurrency_cap_applies_to_submit_routes_only(world):
    world["row"] = (_token(scopes=["media:submit", "media:read"]), _owner())
    world["in_flight"] = 1
    exc = _refusal(["media:submit"])
    assert exc.status_code == 429
    assert exc.detail["code"] == "service_token_concurrency_limit"
    assert (exc.detail["limit"], exc.detail["in_flight"]) == (1, 1)
    assert exc.headers["Retry-After"] == "30"
    user, _, _ = _call(["media:read"])
    assert user.id == 42


def test_no_refusal_audit_carries_the_token_or_its_digest(world):
    world["row"] = (_token(secret_hash="0" * 64), _owner())
    _refusal(["media:read"])
    _refusal([])
    assert world["audits"]
    blob = repr(world["audits"])
    assert _RAW not in blob
    assert fmt.digest(_RAW) not in blob
    assert "s" * 43 not in blob


def test_verify_checks_the_secret_before_revealing_expiry(monkeypatch):
    expired = _token(expires_at=datetime.now(UTC) - timedelta(days=1))
    monkeypatch.setattr(
        service_token_queries, "get_token_with_owner", lambda db, u: (expired, _owner())
    )
    no_db: Any = None
    result = service_token_service.verify(no_db, fmt.build(_UUID, "t" * 43))
    assert result.outcome is service_token_service.VerifyOutcome.DIGEST_MISMATCH
