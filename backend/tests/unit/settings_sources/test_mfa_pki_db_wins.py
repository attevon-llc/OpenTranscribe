"""An admin who turns MFA or PKI off in the UI is not overruled by a ``true`` in .env.

``MFA_ENABLED`` and ``PKI_ENABLED`` were read as ``db value OR env value`` at four sites, so
a .env ``true`` could never be turned off from Settings. ``DynamicAuthSettings`` already
resolves DB > .env > default; every site uses that one answer and nothing else.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from app.api.endpoints.auth import methods
from app.api.endpoints.auth import mfa_tokens
from app.api.endpoints.auth import pki
from app.auth.mfa_policy import mfa_required_for_user
from app.core.auth_settings import get_auth_settings
from app.core.config import settings
from app.services.auth.auth_config_service import AuthConfigService


@pytest.fixture
def db_off_env_on(monkeypatch):
    """The admin saved MFA and PKI off; .env still says on (and MFA mandatory)."""
    rows = {"mfa_enabled": "false", "pki_enabled": "false"}
    monkeypatch.setattr(
        AuthConfigService, "get_config", staticmethod(lambda db, key: rows.get(key))
    )
    monkeypatch.setattr(settings, "MFA_ENABLED", True)
    monkeypatch.setattr(settings, "MFA_REQUIRED", True)
    monkeypatch.setattr(settings, "PKI_ENABLED", True)
    return MagicMock()


def _unwrapped(endpoint):
    """The handler without the rate limiter, which needs a live request and Redis."""
    return getattr(endpoint, "__wrapped__", endpoint)


def test_mfa_policy_is_off_when_the_database_says_off(db_off_env_on):
    assert mfa_required_for_user(get_auth_settings(db_off_env_on)) is False


def test_is_mfa_enabled_follows_the_database(db_off_env_on):
    assert mfa_tokens._is_mfa_enabled(db_off_env_on) is False


def test_auth_methods_advertises_the_database_value(db_off_env_on):
    body = _unwrapped(methods.get_auth_methods)(MagicMock(), MagicMock(), db_off_env_on)

    assert body.mfa_enabled is False
    assert body.pki_enabled is False
    assert "pki" not in body.methods


def test_pki_login_is_refused_when_the_database_says_off(db_off_env_on):
    with pytest.raises(HTTPException) as refused:
        _unwrapped(pki.pki_login)(MagicMock(), MagicMock(), db_off_env_on)

    assert refused.value.status_code == 400
