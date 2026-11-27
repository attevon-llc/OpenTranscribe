"""What escapes ``ldap_authenticate`` and the login config resolution, and what does not.

``ldap_authenticate`` turns a directory failure (an ``LDAPException``) into a refusal, but
any other exception type propagates, with both connections still closed. The same holds for
``_resolve_login_config``: only a ``SQLAlchemyError`` falls back to the environment, and a
database overload is re-raised so the login answers 503. These are the behaviours as they
are today, pinned so a rewrite cannot change them silently.
"""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace
from typing import Any
from typing import cast
from unittest.mock import MagicMock

import pytest
from ldap3.core.exceptions import LDAPException
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.orm import Session

from app.api.endpoints.auth import authenticators
from app.auth.ldap_auth import LdapConfig
from app.auth.ldap_auth import ldap_authenticate
from app.core import auth_settings as auth_settings_module
from app.core import config as core_config
from app.core.db_overload import overload_cause
from tests.fixtures.ldap_directory_fake import SEARCH_BASE
from tests.fixtures.ldap_directory_fake import SERVICE_CREDENTIAL
from tests.fixtures.ldap_directory_fake import SERVICE_DN
from tests.fixtures.ldap_directory_fake import FakeEntry
from tests.fixtures.ldap_directory_fake import install

ALICE_DN = "uid=alice,dc=test"
_DB = MagicMock(spec=Session)


def _cfg(**overrides: Any) -> LdapConfig:
    base = LdapConfig(
        enabled=True,
        server="ldap.test",
        use_ssl=True,
        bind_dn=SERVICE_DN,
        bind_password=SERVICE_CREDENTIAL,
        search_base=SEARCH_BASE,
        user_search_filter="(uid={username})",
    )
    return dataclasses.replace(base, **overrides)


def _use(monkeypatch: pytest.MonkeyPatch, cfg: LdapConfig) -> None:
    monkeypatch.setattr(LdapConfig, "from_env", classmethod(lambda cls: cfg))


class TestNonLdapErrorsEscapeTheLogin:
    def test_a_stray_placeholder_in_the_filter_raises_and_the_service_bind_is_closed(
        self, monkeypatch
    ):
        directory = install(monkeypatch)
        _use(monkeypatch, _cfg(user_search_filter="(cn={x})"))

        with pytest.raises(KeyError):
            ldap_authenticate("alice", "alice-pw")

        assert SERVICE_DN in directory.unbinds()

    def test_a_non_ldap_error_from_the_search_propagates_and_the_service_bind_is_closed(
        self, monkeypatch
    ):
        directory = install(monkeypatch)
        directory.searches[(SEARCH_BASE, "(uid=alice)")] = RuntimeError("search exploded")
        _use(monkeypatch, _cfg())

        with pytest.raises(RuntimeError, match="search exploded"):
            ldap_authenticate("alice", "alice-pw")

        assert SERVICE_DN in directory.unbinds()

    def test_the_error_reaches_the_endpoint_layer_unchanged(self, monkeypatch):
        install(monkeypatch)
        monkeypatch.setattr(
            auth_settings_module,
            "get_auth_settings",
            lambda db: SimpleNamespace(ldap_enabled=True),
        )
        monkeypatch.setattr(
            LdapConfig, "from_db", classmethod(lambda cls, db: _cfg(user_search_filter="(cn={x})"))
        )

        class _NoAccountQuery:
            def filter(self, *criteria: Any) -> _NoAccountQuery:
                return self

            def first(self) -> None:
                return None

        db = SimpleNamespace(query=lambda model: _NoAccountQuery())

        with pytest.raises(KeyError):
            authenticators._authenticate_production_user(cast(Session, db), "alice", "alice-pw")


class TestLoginConfigEdges:
    def test_a_non_database_error_from_from_db_propagates_without_an_env_fallback(
        self, monkeypatch
    ):
        install(monkeypatch)
        env_reads: list[str] = []

        def _from_env(cls: Any) -> LdapConfig:
            env_reads.append("env")
            return _cfg()

        def _broken(cls: Any, db: Any) -> LdapConfig:
            raise RuntimeError("settings service broke")

        monkeypatch.setattr(LdapConfig, "from_env", classmethod(_from_env))
        monkeypatch.setattr(LdapConfig, "from_db", classmethod(_broken))

        with pytest.raises(RuntimeError, match="settings service broke"):
            ldap_authenticate("alice", "alice-pw", db=_DB)

        assert env_reads == []

    def test_a_database_overload_is_reraised_not_swallowed(self, monkeypatch):
        directory = install(monkeypatch)
        overload = PoolTimeoutError("QueuePool limit reached")
        assert overload_cause(overload) is not None

        def _overloaded(cls: Any, db: Any) -> LdapConfig:
            raise overload

        monkeypatch.setattr(LdapConfig, "from_db", classmethod(_overloaded))
        monkeypatch.setattr(LdapConfig, "from_env", classmethod(lambda cls: _cfg()))

        with pytest.raises(PoolTimeoutError) as raised:
            ldap_authenticate("alice", "alice-pw", db=_DB)

        assert raised.value is overload
        assert directory.calls == []

    def test_an_unset_key_with_an_empty_env_value_uses_the_per_field_default(self, monkeypatch):
        monkeypatch.setattr(core_config.settings, "LDAP_USERNAME_ATTR", "")
        monkeypatch.setattr(
            "app.core.auth_settings.get_auth_settings",
            lambda db: SimpleNamespace(get=lambda key: None),
        )

        assert LdapConfig.from_db(_DB).username_attr == "uid"


def test_a_directory_failure_is_still_a_refusal(monkeypatch):
    """The control for the class above: an LDAPException is the one thing the login absorbs."""
    directory = install(monkeypatch)
    directory.add_user(FakeEntry(ALICE_DN, {"uid": "alice", "mail": "a@test.example"}), "pw")
    directory.searches[(SEARCH_BASE, "(uid=alice)")] = LDAPException("directory down")
    _use(monkeypatch, _cfg())

    assert ldap_authenticate("alice", "pw") is None
    assert SERVICE_DN in directory.unbinds()
