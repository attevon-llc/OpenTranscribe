"""A service account can never become a person: sign-in, linking and identity edits (#1393).

Light half of section 9 of the design: the shared predicates and the linking rule. The
HTTP half (admin routes, shares, SCIM, directory search) is ``tests/api/test_service_account_guards.py``.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.auth import account_linking
from app.auth import service_accounts
from app.core.exceptions import AuthenticationError
from app.core.exceptions import ConflictError

_SERVICE: Any = SimpleNamespace(id=5, auth_type="service", role="user", email="s@x.invalid")
_PERSON: Any = SimpleNamespace(id=6, auth_type="local", role="user", email="p@example.com")


@pytest.fixture(autouse=True)
def _no_audit(monkeypatch):
    monkeypatch.setattr(account_linking.audit_logger, "log", lambda **kw: None)


def test_a_service_account_is_not_interactive() -> None:
    with pytest.raises(AuthenticationError):
        service_accounts.assert_interactive_account(_SERVICE)
    service_accounts.assert_interactive_account(_PERSON)


def test_a_service_account_target_is_refused_with_the_fixed_code() -> None:
    with pytest.raises(ConflictError) as caught:
        service_accounts.refuse_service_account_target(_SERVICE)
    detail: Any = caught.value.detail
    assert detail["code"] == "service_account_not_editable"
    service_accounts.refuse_service_account_target(_PERSON)


def test_email_linking_never_takes_over_a_service_account() -> None:
    with pytest.raises(AuthenticationError):
        account_linking.assert_email_link_permitted(
            _SERVICE,
            provider="oidc",
            source_identifier="sub-1",
            email_verified=True,
            failure_detail="Invalid credentials",
        )
    account_linking.assert_email_link_permitted(
        _PERSON,
        provider="oidc",
        source_identifier="sub-1",
        email_verified=True,
        failure_detail="Invalid credentials",
    )


def test_provider_id_matching_never_resolves_to_a_service_account() -> None:
    with pytest.raises(AuthenticationError):
        account_linking.assert_provider_id_link_permitted(
            _SERVICE,
            provider="ldap",
            source_identifier="uid",
            asserted_email=None,
            failure_detail="Invalid credentials",
        )


def test_email_to_a_reserved_invalid_domain_is_never_delivered() -> None:
    assert service_accounts.is_undeliverable_address("service-ab@service-account.invalid")
    assert service_accounts.is_undeliverable_address("X@Foo.INVALID")
    assert not service_accounts.is_undeliverable_address("person@example.com")
    assert not service_accounts.is_undeliverable_address("a@invalid.example.com")


def test_the_mail_chokepoint_never_sends_to_a_service_account(monkeypatch) -> None:
    from app.services.auth.email_service import EmailService

    service = EmailService()
    looked_up: list[bool] = []
    monkeypatch.setattr(service, "_designated_config", lambda: looked_up.append(True))
    service._send_email(
        "service-ab@service-account.invalid", "Subject", "<p>x</p>", "x", sensitive=True
    )
    assert looked_up == []


def test_a_new_session_is_never_minted_for_a_service_account(monkeypatch) -> None:
    from app.auth import refresh_tokens
    from app.auth.token_service import token_service

    monkeypatch.setattr(refresh_tokens, "is_service_account_id", lambda db, user_id: True)
    no_db: Any = None
    with pytest.raises(AuthenticationError):
        token_service.create_refresh_token(no_db, 5, "uuid", "user")
