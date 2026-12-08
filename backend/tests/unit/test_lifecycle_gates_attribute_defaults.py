"""Attribute defaults and service-account exemptions of the lifecycle gates (mutation survivors).

The gates read account attributes with ``getattr`` defaults and exempt a service account
(issue #1393) from the password-change and banner gates. A real ``User`` always carries
every attribute, so the existing suites never ran a stand-in without one and never gave a
service account a pending obligation: an exemption that stopped applying, or a default
that stopped being safe, changed nothing they could see. Pure: no database.
"""

# mypy: disable-error-code="arg-type"
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.api.endpoints.auth import lifecycle_gates as gates
from app.auth.audit_events import AuditEventType
from app.core.auth_types import AUTH_TYPE_SERVICE
from app.core.config import settings

ORDINARY_PATH = f"{settings.API_PREFIX}/files"


def _request(path: str = ORDINARY_PATH) -> Any:
    return SimpleNamespace(
        scope={"route": SimpleNamespace(path=path)},
        url=SimpleNamespace(path=path),
        client=SimpleNamespace(host="198.51.100.9"),
        headers={"User-Agent": "pytest"},
        state=SimpleNamespace(),
        cookies={},
    )


class TestPasswordChangeOwed:
    def test_a_local_account_owing_a_change_is_barred_on_an_ordinary_route(self):
        user = SimpleNamespace(auth_type="local", must_change_password=True)

        assert gates._password_change_owed(user, _request()) is True

    def test_a_service_account_has_no_password_to_rotate(self):
        user = SimpleNamespace(auth_type=AUTH_TYPE_SERVICE, must_change_password=True)

        assert gates._password_change_owed(user, _request()) is False

    def test_an_account_without_the_flag_owes_nothing(self):
        user = SimpleNamespace(auth_type="local")

        assert gates._password_change_owed(user, _request()) is False


class TestBannerRefusalReason:
    @pytest.fixture(autouse=True)
    def _banner_on(self, monkeypatch):
        monkeypatch.setattr(gates, "_banner_requirement", lambda db: (True, None))

    def test_a_local_account_that_never_acknowledged_is_refused(self):
        user = SimpleNamespace(auth_type="local", banner_acknowledged_at=None)

        assert gates._banner_refusal_reason(user, _request(), None) == "never_acknowledged"

    def test_a_service_account_has_no_person_to_consent(self):
        user = SimpleNamespace(auth_type=AUTH_TYPE_SERVICE, banner_acknowledged_at=None)

        assert gates._banner_refusal_reason(user, _request(), None) is None


class TestOptionalAuthAdmission:
    def test_an_account_without_an_active_flag_is_not_admitted(self):
        assert gates.admitted_on_optional_auth(SimpleNamespace(), _request(), None) is False


class TestLifecycleDenialRecordDefaults:
    def test_an_account_without_email_or_id_is_recorded_with_empty_username_and_no_id(
        self, monkeypatch
    ):
        events: list[dict] = []
        monkeypatch.setattr(gates.audit_logger, "log", lambda **kw: events.append(kw))

        gates._audit_lifecycle_denial(
            AuditEventType.AUTH_ACCOUNT_DISABLED,
            SimpleNamespace(),
            _request(),
            error_code="X",
            details={},
        )

        (event,) = events
        assert event["username"] == ""
        assert event["user_id"] is None
