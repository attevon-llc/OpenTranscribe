"""Pin the LDAP directory OFF for a test, whatever the database's ``auth_config`` holds.

A developer stack's database is long-lived: an admin who enabled a directory there once leaves
``ldap_enabled=true`` behind, and every local-password login that misses then tries the
directory. An unreachable directory is an outage, which the login correctly answers with a
uniform 503 rather than the 401 a wrong password earns. A test whose contract is the local
password path says so and states that premise itself, rather than inheriting whatever the
database happens to hold.

Opt in per module with ``pytestmark = pytest.mark.usefixtures("directory_off")`` or per test.
Everything except ``ldap_enabled`` is still read from the real settings, so session and lockout
policy are unchanged. Patches the source module (the directory authenticator resolves the
function inside its body) and the name ``login`` bound at import.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.api.endpoints.auth import login as login_module
from app.core import auth_settings as auth_settings_module


class _DirectoryOff:
    """The real settings object, with the directory switched off."""

    ldap_enabled = False

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


@pytest.fixture
def directory_off(monkeypatch) -> None:
    real = auth_settings_module.get_auth_settings

    def _pinned(db, *args, **kwargs):
        return _DirectoryOff(real(db, *args, **kwargs))

    monkeypatch.setattr(auth_settings_module, "get_auth_settings", _pinned)
    monkeypatch.setattr(login_module, "get_auth_settings", _pinned)
