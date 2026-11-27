"""Edge behaviour of the LDAP directory layer that no other test pinned.

Server keywords, ``str.format`` semantics of the configured search filter, which exceptions
``_close_connection`` swallows, the label a refused bind closes under, the ERROR records the
refusal paths write, the admin check without a connection to ask, and the probe session when
the server cannot even be built. Written against the public contract (``ldap_directory``,
``ldap_auth._is_ldap_admin``, ``ldap_probe.ldap_directory_session``) and the scripted
directory in ``tests/fixtures/ldap_directory_fake.py``.
"""

from __future__ import annotations

import dataclasses
import logging
from typing import Any
from typing import cast

import pytest
from ldap3 import ALL
from ldap3 import Connection
from ldap3.core.exceptions import LDAPBindError
from ldap3.core.exceptions import LDAPException

from app.auth import ldap_directory
from app.auth import ldap_probe
from app.auth.ldap_auth import LdapConfig
from app.auth.ldap_auth import _is_ldap_admin
from app.auth.ldap_directory import CLEARTEXT_REFUSAL
from app.auth.ldap_directory import LdapCaFileError
from app.auth.ldap_directory import LdapFilterTemplateError
from app.auth.ldap_directory import _bind_service_account
from app.auth.ldap_directory import _close_connection
from app.auth.ldap_directory import _connect_and_bind
from app.auth.ldap_directory import _get_ldap_server
from app.auth.ldap_directory import _search_ldap_user
from tests.fixtures import ldap_directory_fake
from tests.fixtures.ldap_directory_fake import SEARCH_BASE
from tests.fixtures.ldap_directory_fake import SERVICE_CREDENTIAL
from tests.fixtures.ldap_directory_fake import SERVICE_DN
from tests.fixtures.ldap_directory_fake import bound_service_connection
from tests.fixtures.ldap_directory_fake import install

STAFF = "CN=Staff,DC=test"
ADMINS = "CN=Admins,DC=test"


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


def _directory_records(caplog: pytest.LogCaptureFixture, level: int) -> list[logging.LogRecord]:
    return [
        r for r in caplog.records if r.name == ldap_directory.logger.name and r.levelno == level
    ]


class TestServerKeywords:
    def test_the_server_is_built_with_exactly_these_keywords(self, monkeypatch):
        directory = install(monkeypatch)

        _get_ldap_server(_cfg(port=1636, timeout=7))

        (_, host, kwargs) = next(c for c in directory.calls if c[0] == "server")
        assert host == "ldap.test"
        assert set(kwargs) == {"port", "use_ssl", "get_info", "connect_timeout", "tls"}
        assert kwargs["get_info"] == ALL
        assert (kwargs["port"], kwargs["use_ssl"], kwargs["connect_timeout"]) == (1636, True, 7)


class TestSearchFilterFormat:
    def test_doubled_braces_render_as_single_braces(self, monkeypatch):
        directory = install(monkeypatch)
        conn = bound_service_connection(directory)
        cfg = _cfg(user_search_filter="(cn={{literal}}{username})")

        assert _search_ldap_user(cfg, conn, "alice", "alice") is None

        filters = [s["filter"] for s in directory.searches_made()]
        assert filters[0] == "(cn={literal}alice)"

    def test_an_unknown_placeholder_is_a_directory_configuration_error(self, monkeypatch):
        directory = install(monkeypatch)
        conn = bound_service_connection(directory)

        with pytest.raises(LdapFilterTemplateError):
            _search_ldap_user(_cfg(user_search_filter="(cn={other})"), conn, "alice", "alice")

        assert directory.searches_made() == []

    def test_the_template_error_is_an_ldap_exception(self):
        assert issubclass(LdapFilterTemplateError, LDAPException)

    @pytest.mark.parametrize("typed", ["{username}", "{x}", "{{", "}}", "a{b}c"])
    def test_braces_in_the_login_name_are_inserted_as_data(self, monkeypatch, typed):
        directory = install(monkeypatch)
        conn = bound_service_connection(directory)

        _search_ldap_user(_cfg(), conn, typed, typed)

        assert directory.searches_made()[0]["filter"] == f"(uid={typed})"

    def test_the_login_name_is_escaped_before_it_is_inserted(self, monkeypatch):
        directory = install(monkeypatch)
        conn = bound_service_connection(directory)

        _search_ldap_user(_cfg(), conn, "a*)(b", "a*)(b")

        assert directory.searches_made()[0]["filter"] == "(uid=a\\2a\\29\\28b)"


class TestCloseConnection:
    def test_an_ldap_exception_from_unbind_is_swallowed(self, caplog):
        class _Broken:
            def unbind(self) -> None:
                raise LDAPException("session already terminated")

        with caplog.at_level(logging.DEBUG, logger=ldap_directory.logger.name):
            _close_connection(cast(Connection, _Broken()), "user")

        assert "session already terminated" in caplog.text

    def test_any_other_exception_type_propagates(self):
        class _Broken:
            def unbind(self) -> None:
                raise RuntimeError("not a socket problem")

        with pytest.raises(RuntimeError, match="not a socket problem"):
            _close_connection(cast(Connection, _Broken()), "user")

    def test_none_is_a_no_op(self, caplog):
        with caplog.at_level(logging.DEBUG, logger=ldap_directory.logger.name):
            _close_connection(None, "user")

        assert caplog.records == []

    def test_a_refused_bind_is_closed_under_the_refused_label(self, monkeypatch, caplog):
        directory = install(monkeypatch)
        directory.bind_errors[SERVICE_DN] = LDAPBindError("invalidCredentials")

        def _failing_unbind(self: Any) -> None:
            raise LDAPException("unbind went wrong")

        monkeypatch.setattr(ldap_directory_fake._Connection, "unbind", _failing_unbind)
        cfg = _cfg()

        with caplog.at_level(logging.DEBUG, logger=ldap_directory.logger.name):
            result = _connect_and_bind(cfg, _get_ldap_server(cfg), SERVICE_DN, SERVICE_CREDENTIAL)

        assert result is None
        assert "Ignored an error while closing the refused LDAP connection" in caplog.text
        assert "unbind went wrong" in caplog.text


class TestRefusalsAreLoggedAtError:
    def test_the_transport_gate_refusal_is_one_error_with_the_gate_message(
        self, monkeypatch, caplog
    ):
        directory = install(monkeypatch)
        cfg = _cfg(use_ssl=False, use_tls=False)

        with caplog.at_level(logging.DEBUG, logger=ldap_directory.logger.name):
            result = _connect_and_bind(cfg, _get_ldap_server(cfg), SERVICE_DN, SERVICE_CREDENTIAL)

        assert result is None
        assert directory.connections == []
        (record,) = _directory_records(caplog, logging.ERROR)
        assert CLEARTEXT_REFUSAL in record.getMessage()

    def test_a_refused_starttls_is_one_error_and_no_bind(self, monkeypatch, caplog):
        directory = install(monkeypatch)
        directory.start_tls_result = False
        cfg = _cfg(use_ssl=False, use_tls=True)

        with caplog.at_level(logging.DEBUG, logger=ldap_directory.logger.name):
            result = _connect_and_bind(cfg, _get_ldap_server(cfg), SERVICE_DN, SERVICE_CREDENTIAL)

        assert result is None
        assert directory.binds() == []
        assert len(_directory_records(caplog, logging.ERROR)) == 1

    def test_a_refused_service_bind_is_one_error_that_is_not_unexpected(self, monkeypatch, caplog):
        install(monkeypatch)
        cfg = _cfg(bind_password="not-the-service-credential")

        with caplog.at_level(logging.DEBUG, logger=ldap_directory.logger.name):
            result = _bind_service_account(cfg, _get_ldap_server(cfg))

        assert result is None
        (record,) = _directory_records(caplog, logging.ERROR)
        assert "Unexpected error" not in record.getMessage()


class TestAdminSignalWithoutAConnectionToAsk:
    @pytest.mark.parametrize("missing", ["connection", "user_dn"])
    def test_recursion_without_a_connection_or_dn_makes_no_directory_call(
        self, monkeypatch, missing
    ):
        directory = install(monkeypatch)
        conn = bound_service_connection(directory)
        cfg = _cfg(admin_groups=ADMINS, recursive_groups=True)
        kwargs: dict[str, Any] = {
            "bind_conn": None if missing == "connection" else conn,
            "user_dn": "" if missing == "user_dn" else "uid=alice,dc=test",
        }

        assert _is_ldap_admin(cfg, "alice", [STAFF], **kwargs) is False
        assert directory.calls == []


class TestProbeSessionWhenTheServerCannotBeBuilt:
    def test_a_bad_ca_file_is_reported_as_a_bind_failure_of_that_type(self, monkeypatch):
        def _unusable(cfg: LdapConfig) -> Any:
            raise LdapCaFileError("The configured LDAP CA certificate file is unusable")

        monkeypatch.setattr(ldap_probe, "_get_ldap_server", _unusable)

        with pytest.raises(ldap_probe.LdapDirectoryUnavailableError) as raised:
            with ldap_probe.ldap_directory_session(_cfg()):
                pytest.fail("the body must not run without a connection")

        assert str(raised.value) == "LDAP bind failed (LdapCaFileError)"
