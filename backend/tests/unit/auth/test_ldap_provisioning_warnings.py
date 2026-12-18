"""The SECURITY warnings LDAP provisioning writes when it rewrites an existing account.

An email change taken from the directory, and a local account switched to directory
authentication, are both account-takeover-relevant events, so each leaves a WARNING starting
with ``SECURITY:`` naming what changed. The refresh and the conversion are exercised on a
transient ``User`` (no database); the dispatch from ``sync_ldap_user_to_db`` is in
``TestSyncDispatchWarnings`` and needs a database.
"""

from __future__ import annotations

import logging
import uuid as uuid_pkg
from typing import Any
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest

from app.auth import account_linking
from app.auth import ldap_auth
from app.core.exceptions import AuthenticationError
from app.models.user import User
from app.services.auth import idp_group_mapping_service
from app.services.auth import idp_login_sync


def _data(uid: str, email: str) -> ldap_auth.LdapUserData:
    return ldap_auth.LdapUserData(
        username=uid, email=email, full_name="Jane", is_admin=False, groups=[]
    )


def _user(**fields: Any) -> User:
    base: dict[str, Any] = {
        "email": "old@example.com",
        "full_name": "Stored",
        "auth_type": "ldap",
        "ldap_uid": "jdoe",
        "role": "user",
        "is_superuser": False,
    }
    base.update(fields)
    return User(**base)


def _security_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.WARNING and r.getMessage().startswith("SECURITY:")
    ]


@pytest.mark.parametrize("path", ["update", "convert"])
def test_an_email_change_is_a_security_warning_naming_both_addresses(path, caplog):
    user = _user(auth_type="local" if path == "convert" else "ldap")
    func = (
        ldap_auth._convert_local_user_to_ldap if path == "convert" else ldap_auth._update_ldap_user
    )

    with caplog.at_level(logging.WARNING, logger="app.auth"):
        func(MagicMock(), user, "jdoe", "new@example.com", _data("jdoe", "new@example.com"))

    (message,) = _security_warnings(caplog)
    assert "old@example.com" in message and "new@example.com" in message
    assert "jdoe" in message
    assert user.email == "new@example.com"


@pytest.mark.parametrize("path", ["update", "convert"])
def test_an_unchanged_or_empty_email_is_not_a_warning_and_never_clears_the_stored_one(path, caplog):
    user = _user(auth_type="local" if path == "convert" else "ldap")
    func = (
        ldap_auth._convert_local_user_to_ldap if path == "convert" else ldap_auth._update_ldap_user
    )

    with caplog.at_level(logging.WARNING, logger="app.auth"):
        func(MagicMock(), user, "jdoe", "", _data("jdoe", ""))
        func(MagicMock(), user, "jdoe", "old@example.com", _data("jdoe", "old@example.com"))

    assert _security_warnings(caplog) == []
    assert user.email == "old@example.com"


def _no_group_mapping(monkeypatch: pytest.MonkeyPatch) -> None:
    """Neutralise group mapping wherever the module under test might look it up."""
    for target in (idp_group_mapping_service, idp_login_sync):
        monkeypatch.setattr(
            target, "resolve_grants", lambda *a, **k: MagicMock(grants_admin=False), raising=False
        )
        monkeypatch.setattr(target, "reconcile_user", lambda *a, **k: None, raising=False)


class TestSyncDispatchWarnings:
    """Pending wave run: these need the database."""

    def test_a_login_that_re_cases_the_email_is_not_an_email_change(
        self, db_session, caplog, monkeypatch
    ):
        """A uid-matched account takes no address the linking guard does not corroborate
        (``emails_agree``), and since audit D9 the address it does corroborate (the same mailbox
        re-cased or re-spaced) is the same identity: no SECURITY warning, and the stored
        normalised address is kept. A different address is refused before any rewrite (next
        test); the warning itself is pinned on ``_apply_directory_profile`` above."""
        uid = f"p3-warn-{uuid_pkg.uuid4().hex[:10]}"
        stored, asserted = f"{uid}@example.com", f"{uid}@Example.COM"
        _no_group_mapping(monkeypatch)
        db_session.add(
            User(
                email=stored,
                hashed_password="x",
                is_active=True,
                is_superuser=False,
                role="user",
                auth_type="ldap",
                ldap_uid=uid,
            )
        )
        db_session.commit()

        with caplog.at_level(logging.WARNING, logger="app.auth"):
            account = idp_login_sync.sync_ldap_user_to_db(db_session, _data(uid, asserted))

        assert not any("changes the email" in m for m in _security_warnings(caplog))
        assert account.ldap_uid == uid
        db_session.expire_all()
        assert db_session.query(User).filter(User.ldap_uid == uid).one().email == stored

    def test_a_login_asserting_a_different_address_is_refused_before_any_rewrite(
        self, db_session, caplog, monkeypatch
    ):
        uid = f"p3-refuse-{uuid_pkg.uuid4().hex[:10]}"
        stored = f"{uid}-old@example.com"
        _no_group_mapping(monkeypatch)
        db_session.add(
            User(
                email=stored,
                hashed_password="x",
                is_active=True,
                is_superuser=False,
                role="user",
                auth_type="ldap",
                ldap_uid=uid,
            )
        )
        db_session.commit()

        with (
            caplog.at_level(logging.WARNING, logger="app.auth"),
            patch.object(account_linking.audit_logger, "log") as audit,
            pytest.raises(AuthenticationError),
        ):
            idp_login_sync.sync_ldap_user_to_db(db_session, _data(uid, f"{uid}-new@example.com"))

        details = audit.call_args.kwargs["details"]
        assert details["reason"] == "provider_id_email_mismatch"
        assert details["stored_email"] == stored
        assert details["asserted_email"] == f"{uid}-new@example.com"
        assert not any("changes the email" in m for m in _security_warnings(caplog))
        db_session.expire_all()
        assert db_session.query(User).filter(User.ldap_uid == uid).one().email == stored

    def test_a_local_account_converted_to_ldap_warns(self, db_session, caplog, monkeypatch):
        uid = f"p3-conv-{uuid_pkg.uuid4().hex[:10]}"
        email = f"{uid}@example.com"
        _no_group_mapping(monkeypatch)
        db_session.add(
            User(
                email=email,
                hashed_password="x",
                is_active=True,
                is_superuser=False,
                role="user",
                auth_type="local",
                ldap_uid=uid,
            )
        )
        db_session.commit()

        with caplog.at_level(logging.WARNING, logger="app.auth"):
            idp_login_sync.sync_ldap_user_to_db(db_session, _data(uid, email))

        (message,) = _security_warnings(caplog)
        assert email in message
