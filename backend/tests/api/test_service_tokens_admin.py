"""The super_admin API for service accounts and tokens (issue #1393, design 13). Wave run."""

from __future__ import annotations

from datetime import UTC
from datetime import datetime
from datetime import timedelta
from uuid import uuid4

import pytest

from app.auth import audit as audit_module
from app.auth.audit_events import AuditEventType
from app.models.service_token import ServiceToken

_BASE = "/api/admin/service-accounts"


@pytest.fixture
def audits(monkeypatch) -> list[dict]:
    seen: list[dict] = []
    original = audit_module.audit_logger.log

    def record(**kwargs):
        seen.append(kwargs)
        return original(**kwargs)

    monkeypatch.setattr(audit_module.audit_logger, "log", record)
    return seen


@pytest.fixture
def account(client, super_admin_token_headers) -> dict:
    response = client.post(
        _BASE, headers=super_admin_token_headers, json={"name": f"e2e-svc-{uuid4().hex[:8]}"}
    )
    assert response.status_code == 201, response.text
    body: dict = response.json()
    return body


def _issue(client, headers, account_uuid: str, **body) -> dict:
    payload = {"name": "ingest", "scopes": ["media:read"], **body}
    response = client.post(f"{_BASE}/{account_uuid}/tokens", headers=headers, json=payload)
    assert response.status_code == 201, response.text
    created: dict = response.json()
    return created


def test_create_account_then_token_returns_the_plaintext_once(
    client, super_admin_token_headers, audits, account, db_session
):
    # ``audits`` precedes ``account``: pytest sets fixtures up in argument order, and the
    # account's creation audit is one of the two this test asserts.
    created = _issue(client, super_admin_token_headers, account["uuid"])
    assert created["token"].startswith("otst_" + created["uuid"].replace("-", "") + "_")
    assert created["display_status"] == "active"

    listed = client.get(f"{_BASE}/{account['uuid']}/tokens", headers=super_admin_token_headers)
    assert listed.status_code == 200
    assert created["token"] not in listed.text
    assert "token" not in listed.json()["items"][0]
    stored = db_session.query(ServiceToken).filter_by(uuid=created["uuid"]).one()
    assert stored.secret_hash not in listed.text
    assert created["token"] not in repr(audits)
    assert stored.secret_hash not in repr(audits)

    events = {a["event_type"] for a in audits}
    assert {AuditEventType.SERVICE_ACCOUNT_CREATE, AuditEventType.SERVICE_TOKEN_CREATE} <= events
    token_event = next(a for a in audits if a["event_type"] == AuditEventType.SERVICE_TOKEN_CREATE)
    assert token_event["target_user_id"] != token_event["user_id"]


def test_the_account_list_pages_by_cursor(client, super_admin_token_headers):
    for _ in range(3):
        client.post(_BASE, headers=super_admin_token_headers, json={"name": "e2e-svc-page"})
    first = client.get(_BASE, headers=super_admin_token_headers, params={"limit": 2})
    assert first.status_code == 200
    page = first.json()
    assert len(page["items"]) == 2
    assert page["next_cursor"] == page["items"][-1]["uuid"]
    second = client.get(
        _BASE, headers=super_admin_token_headers, params={"limit": 2, "cursor": page["next_cursor"]}
    )
    assert second.status_code == 200
    assert not {i["uuid"] for i in second.json()["items"]} & {i["uuid"] for i in page["items"]}


def test_a_bad_cursor_is_400(client, super_admin_token_headers):
    response = client.get(_BASE, headers=super_admin_token_headers, params={"cursor": "nope"})
    assert response.status_code == 400


def test_a_human_account_uuid_is_404(client, super_admin_token_headers, normal_user):
    response = client.get(f"{_BASE}/{normal_user.uuid}/tokens", headers=super_admin_token_headers)
    assert response.status_code == 404


def test_an_inactive_account_gets_no_token(client, super_admin_token_headers, account, db_session):
    from app.models.user import User

    row = db_session.query(User).filter_by(uuid=account["uuid"]).one()
    row.is_active = False
    db_session.commit()
    response = client.post(
        f"{_BASE}/{account['uuid']}/tokens",
        headers=super_admin_token_headers,
        json={"name": "x", "scopes": ["media:read"]},
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "service_account_inactive"


def test_rotate_with_no_grace_revokes_the_old_token(
    client, super_admin_token_headers, account, db_session
):
    old = _issue(client, super_admin_token_headers, account["uuid"])
    response = client.post(
        f"{_BASE}/{account['uuid']}/tokens/{old['uuid']}/rotate",
        headers=super_admin_token_headers,
        json={"grace_period_hours": 0},
    )
    assert response.status_code == 201, response.text
    new = response.json()
    assert new["token"] != old["token"]
    row = db_session.query(ServiceToken).filter_by(uuid=old["uuid"]).one()
    db_session.refresh(row)
    assert row.revoked_at is not None
    again = client.post(
        f"{_BASE}/{account['uuid']}/tokens/{old['uuid']}/rotate",
        headers=super_admin_token_headers,
        json={},
    )
    assert again.status_code == 409
    assert again.json()["detail"]["code"] == "service_token_not_active"


def test_rotate_with_grace_shortens_the_old_expiry(
    client, super_admin_token_headers, account, db_session
):
    old = _issue(client, super_admin_token_headers, account["uuid"])
    response = client.post(
        f"{_BASE}/{account['uuid']}/tokens/{old['uuid']}/rotate",
        headers=super_admin_token_headers,
        json={"grace_period_hours": 24},
    )
    assert response.status_code == 201
    row = db_session.query(ServiceToken).filter_by(uuid=old["uuid"]).one()
    db_session.refresh(row)
    assert row.revoked_at is None
    assert row.expires_at <= datetime.now(UTC) + timedelta(hours=24, minutes=1)
    assert row.replaced_by_id is not None


def test_revoke_is_idempotent_and_takes_effect_immediately(
    client, super_admin_token_headers, account
):
    created = _issue(client, super_admin_token_headers, account["uuid"])
    url = f"{_BASE}/{account['uuid']}/tokens/{created['uuid']}"
    first = client.delete(url, headers=super_admin_token_headers)
    second = client.delete(url, headers=super_admin_token_headers)
    assert first.status_code == second.status_code == 200
    assert first.json()["revoked_at"] == second.json()["revoked_at"]
    refused = client.get(
        f"/api/files/{uuid4()}", headers={"Authorization": f"Bearer {created['token']}"}
    )
    assert refused.status_code == 401
    assert refused.json()["detail"]["code"] == "service_token_revoked"


@pytest.mark.parametrize("headers_fixture", ["admin_token_headers", "user_token_headers"])
def test_only_a_super_admin_reaches_the_api(client, request, headers_fixture):
    headers = request.getfixturevalue(headers_fixture)
    assert client.get(_BASE, headers=headers).status_code == 403
    assert client.post(_BASE, headers=headers, json={"name": "x"}).status_code == 403


def test_deleting_the_account_removes_its_tokens(
    client, super_admin_token_headers, account, db_session
):
    created = _issue(client, super_admin_token_headers, account["uuid"])
    response = client.delete(
        f"/api/admin/users/{account['uuid']}", headers=super_admin_token_headers
    )
    assert response.status_code == 200, response.text
    assert db_session.query(ServiceToken).filter_by(uuid=created["uuid"]).count() == 0
