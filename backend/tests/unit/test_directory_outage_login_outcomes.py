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


def test_a_local_account_with_a_wrong_password_gets_the_same_503_and_is_marked_for_counting(
    monkeypatch, directory
):
    """A 401 here next to a 503 for an unknown name is an account-enumeration oracle (OWASP
    Authentication Cheat Sheet, "Authentication and Error Messages"). The guess is flagged
    so the login endpoint still counts it toward that account's lockout."""
    _use_account(monkeypatch, _account(AUTH_TYPE_LOCAL), local_ok=False)

    with pytest.raises(DirectoryUnavailableError) as raised:
        _login()

    assert raised.value.local_password_refused is True


def _outage_for(monkeypatch, account: Any, *, local_ok: bool = False) -> DirectoryUnavailableError:
    _use_account(monkeypatch, account, local_ok=local_ok)
    with pytest.raises(DirectoryUnavailableError) as raised:
        _login()
    return raised.value


def test_unknown_name_and_local_wrong_password_are_indistinguishable_in_an_outage(
    monkeypatch, directory
):
    unknown = _outage_for(monkeypatch, None)
    local = _outage_for(monkeypatch, _account(AUTH_TYPE_LOCAL))
    fallback = _outage_for(monkeypatch, _account(AUTH_TYPE_LDAP, allow_local_fallback=True))
    directory_only = _outage_for(monkeypatch, _account(AUTH_TYPE_LDAP))

    for other in (local, fallback, directory_only):
        assert other.status_code == unknown.status_code == 503
        assert other.detail == unknown.detail
        assert other.headers == unknown.headers
        assert str(other) == str(unknown)


def test_only_a_local_password_that_was_checked_is_marked_for_counting(monkeypatch, directory):
    assert _outage_for(monkeypatch, None).local_password_refused is False
    assert _outage_for(monkeypatch, _account(AUTH_TYPE_LDAP)).local_password_refused is False
    assert _outage_for(monkeypatch, _account(AUTH_TYPE_LOCAL)).local_password_refused is True
    fallback = _account(AUTH_TYPE_LDAP, allow_local_fallback=True)
    assert _outage_for(monkeypatch, fallback).local_password_refused is True


def test_a_login_that_ran_no_local_hash_pays_for_the_same_hashes(monkeypatch, directory):
    """A refused local login hashes twice (raw-SQL path, then the ORM fallback); an unknown
    name or a directory-only account would answer faster by exactly that, so it burns them."""
    burned: list[int] = []
    monkeypatch.setattr(authenticators, "burn_password_verification", lambda: burned.append(1))

    _outage_for(monkeypatch, None)
    _outage_for(monkeypatch, _account(AUTH_TYPE_LDAP))
    assert len(burned) == 2 * authenticators._LOCAL_MISS_HASH_COUNT

    burned.clear()
    _outage_for(monkeypatch, _account(AUTH_TYPE_LOCAL))
    assert burned == []


def test_a_local_account_with_the_correct_password_still_signs_in_during_the_outage(
    monkeypatch, directory
):
    _use_account(monkeypatch, _account(AUTH_TYPE_LOCAL), local_ok=True)

    assert _login() == (*LOCAL_RESULT, AUTH_TYPE_LOCAL)


class _Endpoint:
    """The login endpoint with ``_perform_authentication`` raising a chosen outage."""

    def __init__(self, monkeypatch, *, local_password_refused: bool, locked: bool = False):
        self.recorded: list[tuple[Any, ...]] = []
        self.audited: list[dict[str, Any]] = []
        outage = DirectoryUnavailableError(
            SIGN_IN_UNAVAILABLE_DETAIL,
            headers=retry_after_headers(),
            local_password_refused=local_password_refused,
        )

        def _unavailable(db: Any, username: str, password: str) -> Any:
            raise outage

        def _record(identifier: str, success: bool, exempt_from_lockout: bool = False) -> Any:
            self.recorded.append((identifier, success, exempt_from_lockout))
            return locked, None

        account = SimpleNamespace(
            email="alice@test.example", allow_local_fallback=False, role="user"
        )
        monkeypatch.setattr(login_module, "_perform_authentication", _unavailable)
        monkeypatch.setattr(login_module, "check_and_record_attempt", _record)
        monkeypatch.setattr(
            login_module,
            "get_auth_settings",
            lambda db: SimpleNamespace(account_lockout_threshold=3),
        )
        self.lookups: list[tuple[Any, ...]] = []

        def _lookup(*args: Any) -> Any:
            self.lookups.append(args)
            return account

        monkeypatch.setattr(login_module, "_resolve_lockout_account", _lookup)
        monkeypatch.setattr(
            login_module, "get_lockout_info", lambda identifier: {"failed_attempts": 1}
        )
        monkeypatch.setattr(
            login_module.audit_logger, "log_login_failure", lambda **kw: self.audited.append(kw)
        )
        monkeypatch.setattr(login_module.audit_logger, "log_account_lockout", lambda **kw: None)

    def call(self) -> DirectoryUnavailableError:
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
        return raised.value


def test_the_login_endpoint_audits_the_outage_and_records_no_attempt(monkeypatch):
    endpoint = _Endpoint(monkeypatch, local_password_refused=False)

    raised = endpoint.call()

    assert raised.status_code == 503
    assert endpoint.recorded == []
    assert [a["error_code"] for a in endpoint.audited] == ["DIRECTORY_UNAVAILABLE"]
    assert endpoint.audited[0]["auth_method"] == AUTH_TYPE_LDAP


def test_a_refused_local_password_counts_toward_lockout_and_answers_the_same_503(monkeypatch):
    uncounted = _Endpoint(monkeypatch, local_password_refused=False).call()
    endpoint = _Endpoint(monkeypatch, local_password_refused=True)

    counted = endpoint.call()

    assert endpoint.recorded == [("alice@test.example", False, False)]
    assert (counted.status_code, counted.detail, counted.headers) == (
        uncounted.status_code,
        uncounted.detail,
        uncounted.headers,
    )
    assert [a["error_code"] for a in endpoint.audited] == [
        "DIRECTORY_UNAVAILABLE",
        "INVALID_CREDENTIALS",
    ]


def test_an_already_locked_local_account_still_answers_503_not_401(monkeypatch):
    """A 401 for a locked account only, next to a 503 for everything else, would reveal it."""
    endpoint = _Endpoint(monkeypatch, local_password_refused=True, locked=True)

    raised = endpoint.call()

    assert raised.status_code == 503
    assert endpoint.recorded == [("alice@test.example", False, False)]


@pytest.mark.parametrize("local_password_refused", [False, True])
def test_an_outage_runs_the_one_account_lookup_whether_or_not_the_guess_is_counted(
    monkeypatch, local_password_refused
):
    """A lookup only for local accounts would put an existence signal into the timing."""
    endpoint = _Endpoint(monkeypatch, local_password_refused=local_password_refused)

    endpoint.call()

    assert len(endpoint.lookups) == 1


def test_a_counting_failure_never_changes_the_outage_answer(monkeypatch):
    uncounted = _Endpoint(monkeypatch, local_password_refused=False).call()
    endpoint = _Endpoint(monkeypatch, local_password_refused=True)

    def _store_down(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("lockout store down")

    monkeypatch.setattr(login_module, "check_and_record_attempt", _store_down)

    raised = endpoint.call()

    assert (raised.status_code, raised.detail, raised.headers) == (
        uncounted.status_code,
        uncounted.detail,
        uncounted.headers,
    )


def test_a_lockout_exempt_account_is_recorded_for_audit_only_during_an_outage(monkeypatch):
    endpoint = _Endpoint(monkeypatch, local_password_refused=True)
    monkeypatch.setattr(
        login_module,
        "_resolve_lockout_account",
        lambda *a: SimpleNamespace(
            email="alice@test.example", allow_local_fallback=True, role="super_admin"
        ),
    )

    endpoint.call()

    assert endpoint.recorded == [("alice@test.example", False, True)]
