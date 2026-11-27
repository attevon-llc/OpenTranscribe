"""``POST /api/auth/token`` with a broken directory setup fails closed as the uniform 401.

A search filter that names an unknown placeholder, or an unexpected error while talking to the
directory, used to escape ``ldap_authenticate`` and reach the client as a 500. It is now a
logged refusal: the same 401 and ``WWW-Authenticate`` header as a wrong password, counted as a
failed attempt, with no word of the cause in the body.
"""

from __future__ import annotations

import dataclasses
import uuid as uuid_pkg
from typing import Any

import pytest

from app.api.endpoints.auth import login as login_module
from app.auth.ldap_auth import LdapConfig
from app.core import auth_settings as auth_settings_module
from tests.fixtures.ldap_directory_fake import SEARCH_BASE
from tests.fixtures.ldap_directory_fake import SERVICE_CREDENTIAL
from tests.fixtures.ldap_directory_fake import SERVICE_DN
from tests.fixtures.ldap_directory_fake import install

pytestmark = pytest.mark.unit

REFUSAL = {"detail": "Incorrect username or password"}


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


def test_a_misconfigured_search_filter_is_the_uniform_401(client, monkeypatch, ldap_login):
    _directory, attempts = ldap_login
    monkeypatch.setattr(LdapConfig, "from_db", classmethod(lambda cls, db: _broken_cfg()))

    response = _post(client, f"nobody_{uuid_pkg.uuid4().hex[:8]}")

    assert response.status_code == 401
    assert response.json() == REFUSAL
    assert response.headers["www-authenticate"] == "Bearer"
    assert attempts and all(success is False for _identifier, success in attempts)


def test_an_unexpected_directory_error_is_the_uniform_401_without_the_cause(
    client, monkeypatch, ldap_login
):
    directory, _attempts = ldap_login
    name = f"nobody_{uuid_pkg.uuid4().hex[:8]}"
    directory.searches[(SEARCH_BASE, f"(uid={name})")] = RuntimeError("secret internal detail")
    monkeypatch.setattr(
        LdapConfig,
        "from_db",
        classmethod(lambda cls, db: _broken_cfg(user_search_filter="(uid={username})")),
    )

    response = _post(client, name)

    assert response.status_code == 401
    assert response.json() == REFUSAL
    assert "secret internal detail" not in response.text
