"""A directory outage is a 503, never a failed password: no lockout count, and Retry-After.

OWASP Authentication Cheat Sheet ("Account Lockout" and "Authentication and Error Messages"):
the uniform 401 is for credential outcomes only, and counting infrastructure failures toward
lockout turns an outage into a denial of service. RFC 9110 section 15.6.4 (503) with
section 10.2.3 (Retry-After) is the answer for a temporary inability to serve. The same
holds for a directory misconfiguration (unusable CA file, bad filter template), which no retry
of the user can fix and no password can cause.
"""

from __future__ import annotations

import inspect
from types import SimpleNamespace
from typing import Any
from typing import cast

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session
from starlette.requests import Request

from app.api.endpoints.auth import authenticators
from app.api.endpoints.auth import login as login_module
from app.api.overload_response import SIGN_IN_UNAVAILABLE_DETAIL
from app.api.overload_response import retry_after_headers
from app.auth.ldap_directory import LdapDirectoryUnavailableError
from app.core import auth_settings as auth_settings_module
from app.core.auth_types import AUTH_TYPE_LDAP
from app.core.auth_types import AUTH_TYPE_LOCAL
from app.core.exceptions import DirectoryUnavailableError

DB = cast(Session, SimpleNamespace())
LOCAL_RESULT = ("uuid-1", {"email": "a@test.example"})


def _account(auth_type: str, allow_local_fallback: bool = False) -> Any:
    return SimpleNamespace(
        auth_type=auth_type, allow_local_fallback=allow_local_fallback, email="a@test.example"
    )


@pytest.fixture
def directory(monkeypatch):
    """The login path with LDAP on; ``answer`` is what ``ldap_authenticate`` does."""
    monkeypatch.setattr(
        auth_settings_module, "get_auth_settings", lambda db: SimpleNamespace(ldap_enabled=True)
    )
    state: dict[str, Any] = {"answer": LdapDirectoryUnavailableError("down")}

    def _ldap_authenticate(username: str, password: str, db: Any = None) -> Any:
        if isinstance(state["answer"], Exception):
            raise state["answer"]
        return state["answer"]

    monkeypatch.setattr(authenticators, "ldap_authenticate", _ldap_authenticate)
    return state


def _use_account(monkeypatch, account: Any, *, local_ok: bool, local_permitted: bool = True):
    monkeypatch.setattr(authenticators, "get_user_by_email_or_ldap_uid", lambda db, name: account)
    monkeypatch.setattr(authenticators, "_local_auth_permitted", lambda db, user: local_permitted)
    monkeypatch.setattr(
        authenticators,
        "_authenticate_local_user",
        lambda db, name, password: LOCAL_RESULT if local_ok else None,
    )


def _login(username: str = "alice"):
    return authenticators._authenticate_production_user(DB, username, "pw")


def test_an_unknown_name_with_the_directory_down_is_503_with_retry_after(monkeypatch, directory):
    _use_account(monkeypatch, None, local_ok=False)

    with pytest.raises(DirectoryUnavailableError) as raised:
        _login()

    assert raised.value.status_code == 503
    assert raised.value.detail == SIGN_IN_UNAVAILABLE_DETAIL
    assert raised.value.headers == retry_after_headers()


def test_a_refused_password_is_still_the_uniform_401(monkeypatch, directory):
    directory["answer"] = None
    _use_account(monkeypatch, None, local_ok=False)

    with pytest.raises(HTTPException) as raised:
        _login()

    assert raised.value.status_code == 401
    assert raised.value.detail == "Incorrect username or password"


def test_a_directory_account_with_the_directory_down_is_503_not_a_wrong_password(
    monkeypatch, directory
):
    _use_account(monkeypatch, _account(AUTH_TYPE_LDAP), local_ok=False)

    with pytest.raises(DirectoryUnavailableError):
        _login()


def test_the_local_fallback_still_signs_in_while_the_directory_is_down(monkeypatch, directory):
    _use_account(monkeypatch, _account(AUTH_TYPE_LDAP), local_ok=True)

    assert _login() == (*LOCAL_RESULT, AUTH_TYPE_LOCAL)


def test_a_fallback_account_is_tried_locally_first_and_never_needs_the_directory(
    monkeypatch, directory
):
    _use_account(monkeypatch, _account(AUTH_TYPE_LDAP, allow_local_fallback=True), local_ok=True)

    assert _login() == (*LOCAL_RESULT, AUTH_TYPE_LOCAL)


def test_a_fallback_account_with_a_wrong_local_password_and_the_directory_down_is_503(
    monkeypatch, directory
):
    _use_account(monkeypatch, _account(AUTH_TYPE_LDAP, allow_local_fallback=True), local_ok=False)

    with pytest.raises(DirectoryUnavailableError):
        _login()


def test_a_local_account_with_a_wrong_password_is_401_whatever_the_directory_does(
    monkeypatch, directory
):
    """Its password was checked and refused; the directory was only a second chance, and a
    503 here would let a local account be guessed at without ever counting an attempt."""
    _use_account(monkeypatch, _account(AUTH_TYPE_LOCAL), local_ok=False)

    with pytest.raises(HTTPException) as raised:
        _login()

    assert raised.value.status_code == 401
    assert not isinstance(raised.value, DirectoryUnavailableError)


def test_the_login_endpoint_audits_the_outage_and_records_no_attempt(monkeypatch):
    recorded: list[Any] = []
    audited: list[dict[str, Any]] = []

    def _unavailable(db: Any, username: str, password: str) -> Any:
        raise DirectoryUnavailableError(SIGN_IN_UNAVAILABLE_DETAIL, headers=retry_after_headers())

    monkeypatch.setattr(login_module, "_perform_authentication", _unavailable)
    monkeypatch.setattr(
        login_module, "check_and_record_attempt", lambda *a, **k: recorded.append(a)
    )
    monkeypatch.setattr(
        login_module.audit_logger, "log_login_failure", lambda **kw: audited.append(kw)
    )
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/auth/token",
            "headers": [],
            "client": ("203.0.113.9", 4321),
        }
    )
    endpoint = inspect.unwrap(login_module.login_for_access_token)
    form = SimpleNamespace(username="alice", password="pw")

    with pytest.raises(DirectoryUnavailableError) as raised:
        endpoint(request, None, form, DB)

    assert raised.value.status_code == 503
    assert recorded == []
    assert [a["error_code"] for a in audited] == ["DIRECTORY_UNAVAILABLE"]
    assert audited[0]["auth_method"] == AUTH_TYPE_LDAP
