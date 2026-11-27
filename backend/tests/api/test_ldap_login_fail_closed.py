"""``POST /api/auth/token`` with a broken or unreachable directory fails closed as a 503.

A search filter that names an unknown placeholder, or an unexpected error while talking to the
directory, is a failure to ask, not a wrong password (OWASP Authentication Cheat Sheet,
RFC 9110 section 15.6.4): the answer is 503 with ``Retry-After`` and the generic sign-in
detail, with no word of the cause in the body, and the attempt is not counted toward lockout.
"""

from __future__ import annotations

import dataclasses
import uuid as uuid_pkg
from typing import Any

import pytest

from app.api.endpoints.auth import login as login_module
from app.api.overload_response import SIGN_IN_UNAVAILABLE_DETAIL
from app.api.overload_response import retry_after_headers
from app.auth.ldap_auth import LdapConfig
from app.core import auth_settings as auth_settings_module
from tests.fixtures.ldap_directory_fake import SEARCH_BASE
from tests.fixtures.ldap_directory_fake import SERVICE_CREDENTIAL
from tests.fixtures.ldap_directory_fake import SERVICE_DN
from tests.fixtures.ldap_directory_fake import install

pytestmark = pytest.mark.unit

UNAVAILABLE = {"detail": SIGN_IN_UNAVAILABLE_DETAIL}


def _broken_cfg(**overrides: Any) -> LdapConfig:
    base = LdapConfig(
        enabled=True,
        server="ldap.test",
        use_ssl=True,
        bind_dn=SERVICE_DN,
        bind_password=SERVICE_CREDENTIAL,
        search_base=SEARCH_BASE,
        user_search_filter="(cn={x})",
    )
    return dataclasses.replace(base, **overrides)


@pytest.fixture
def ldap_login(monkeypatch):
    """Real login path, LDAP on, the directory scripted, failed attempts recorded."""
    monkeypatch.setenv("TESTING", "false")
    real = auth_settings_module.get_auth_settings

    class _LdapOn:
        def __init__(self, inner: Any) -> None:
            self._inner = inner
            self.ldap_enabled = True

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

    monkeypatch.setattr(auth_settings_module, "get_auth_settings", lambda db: _LdapOn(real(db)))
    attempts: list[tuple[str, bool]] = []

    def _record(identifier, success, exempt_from_lockout=False):
        attempts.append((identifier, success))
        return False, None

    monkeypatch.setattr(login_module, "check_and_record_attempt", _record)
    return install(monkeypatch), attempts


def _post(client, username: str):
    return client.post(
        "/api/auth/token",
        data={"username": username, "password": "whatever"},
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )


def test_a_misconfigured_search_filter_is_a_503_and_is_not_counted(client, monkeypatch, ldap_login):
    _directory, attempts = ldap_login
    monkeypatch.setattr(LdapConfig, "from_db", classmethod(lambda cls, db: _broken_cfg()))

    response = _post(client, f"nobody_{uuid_pkg.uuid4().hex[:8]}")

    assert response.status_code == 503
    assert response.json() == UNAVAILABLE
    assert response.headers["retry-after"] == retry_after_headers()["Retry-After"]
    assert attempts == []


def test_an_unexpected_directory_error_is_a_503_without_the_cause(client, monkeypatch, ldap_login):
    directory, attempts = ldap_login
    name = f"nobody_{uuid_pkg.uuid4().hex[:8]}"
    directory.searches[(SEARCH_BASE, f"(uid={name})")] = RuntimeError("secret internal detail")
    monkeypatch.setattr(
        LdapConfig,
        "from_db",
        classmethod(lambda cls, db: _broken_cfg(user_search_filter="(uid={username})")),
    )

    response = _post(client, name)

    assert response.status_code == 503
    assert response.json() == UNAVAILABLE
    assert "secret internal detail" not in response.text
    assert attempts == []


def test_a_local_accounts_wrong_password_in_an_outage_is_the_same_503_and_counts(
    client, monkeypatch, ldap_login, normal_user
):
    """A 401 here next to the 503 for an unknown name told a caller the account exists."""
    _directory, attempts = ldap_login
    monkeypatch.setattr(LdapConfig, "from_db", classmethod(lambda cls, db: _broken_cfg()))

    unknown = _post(client, f"nobody_{uuid_pkg.uuid4().hex[:8]}")
    attempts.clear()
    local = _post(client, str(normal_user.email))

    assert local.status_code == unknown.status_code == 503
    assert local.json() == unknown.json() == UNAVAILABLE
    assert local.headers["retry-after"] == unknown.headers["retry-after"]
    assert attempts == [(str(normal_user.email), False)]


def test_a_local_accounts_correct_password_still_signs_in_during_the_outage(
    client, monkeypatch, ldap_login, normal_user
):
    _directory, attempts = ldap_login
    monkeypatch.setattr(LdapConfig, "from_db", classmethod(lambda cls, db: _broken_cfg()))

    response = client.post(
        "/api/auth/token",
        data={"username": str(normal_user.email), "password": "password123"},
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )

    assert response.status_code == 200
    assert attempts == [(str(normal_user.email), True)]
