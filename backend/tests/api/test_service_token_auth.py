"""Service-token authentication over HTTP (issue #1393, design section 17.2). Wave run.

Every refusal shape, revocation on the very next request, the rate and concurrency 429s, the
``last_used_at`` resolution window, and the three external-verifier seams never seeing a token.
"""

from __future__ import annotations

from datetime import UTC
from datetime import datetime
from datetime import timedelta
from uuid import uuid4

import pytest
from starlette.websockets import WebSocketDisconnect

from app.auth import provider_registry
from app.models.media import MediaFile
from app.models.service_token import ServiceToken
from tests.fixtures.service_tokens import bearer
from tests.fixtures.service_tokens import make_service_account
from tests.fixtures.service_tokens import make_token

_READ = f"/api/files/{uuid4()}"


@pytest.fixture
def account(db_session):
    return make_service_account(db_session)


def _code(response) -> str:
    return str(response.json()["detail"]["code"])


def test_a_valid_token_reaches_an_opened_route(client, db_session, account):
    _row, raw = make_token(db_session, account, scopes=("media:read",))
    response = client.get(_READ, headers=bearer(raw))
    assert response.status_code == 404, response.text  # authenticated; the file is unknown


@pytest.mark.parametrize(
    "raw",
    [
        "otst_" + "0" * 32 + "_" + "a" * 43,  # well formed, unknown
        "otst_short",  # malformed
    ],
)
def test_unknown_and_malformed_tokens_share_one_401(client, raw):
    response = client.get(_READ, headers=bearer(raw))
    assert response.status_code == 401
    assert _code(response) == "service_token_invalid"
    assert response.headers["WWW-Authenticate"] == 'Bearer error="invalid_token"'


def test_a_wrong_secret_does_not_reveal_revocation(client, db_session, account):
    row, raw = make_token(db_session, account)
    row.revoked_at = datetime.now(UTC)
    db_session.commit()
    wrong = raw[: -len("x")] + ("y" if raw[-1] != "y" else "z")
    response = client.get(_READ, headers=bearer(wrong))
    assert response.status_code == 401
    assert _code(response) == "service_token_invalid"


def test_revocation_takes_effect_on_the_next_request(client, db_session, account):
    row, raw = make_token(db_session, account)
    assert client.get(_READ, headers=bearer(raw)).status_code == 404
    row.revoked_at = datetime.now(UTC)
    db_session.commit()
    response = client.get(_READ, headers=bearer(raw))
    assert response.status_code == 401
    assert _code(response) == "service_token_revoked"


def test_an_expired_token_is_refused(client, db_session, account):
    _row, raw = make_token(
        db_session, account, created_ago=timedelta(days=2), expires_in=timedelta(days=1)
    )
    response = client.get(_READ, headers=bearer(raw))
    assert response.status_code == 401
    assert _code(response) == "service_token_expired"


def test_a_deactivated_owner_is_refused(client, db_session, account):
    _row, raw = make_token(db_session, account)
    account.is_active = False
    db_session.commit()
    response = client.get(_READ, headers=bearer(raw))
    assert response.status_code == 401
    assert _code(response) == "service_token_owner_inactive"


def test_a_token_in_the_cookie_is_not_accepted(client, db_session, account):
    _row, raw = make_token(db_session, account)
    client.cookies.set("access_token", raw)
    try:
        response = client.get(_READ)
    finally:
        client.cookies.clear()
    assert response.status_code == 401


def test_a_read_only_token_cannot_submit(client, db_session, account):
    _row, raw = make_token(db_session, account, scopes=("media:read",))
    response = client.post("/api/files/prepare", headers=bearer(raw), json={})
    assert response.status_code == 403
    assert _code(response) == "service_token_scope_required"
    assert response.json()["detail"]["required_scopes"] == ["media:submit"]
    assert response.headers["WWW-Authenticate"] == (
        'Bearer error="insufficient_scope", scope="media:submit"'
    )


def test_a_route_that_is_not_opened_refuses_every_token(client, db_session, account):
    _row, raw = make_token(db_session, account)
    response = client.get("/api/users/me", headers=bearer(raw))
    assert response.status_code == 403
    assert _code(response) == "service_token_route_not_permitted"


def test_the_rate_limit_answers_429_with_a_numeric_retry_after(
    client, db_session, account, rate_limiting_enabled
):
    _row, raw = make_token(db_session, account, rate_limit_per_minute=1)
    assert client.get(_READ, headers=bearer(raw)).status_code == 404
    response = client.get(_READ, headers=bearer(raw))
    assert response.status_code == 429
    assert _code(response) == "service_token_rate_limited"
    assert int(response.headers["Retry-After"]) >= 1


def test_the_concurrency_cap_refuses_a_submit_while_a_job_is_in_flight(client, db_session, account):
    _row, raw = make_token(db_session, account, max_concurrent_jobs=1)
    db_session.add(
        MediaFile(
            filename="e2e-svc-inflight.wav",
            user_id=account.id,
            storage_path="none",
            file_size=1,
            content_type="audio/wav",
            status="pending",
        )
    )
    db_session.commit()
    response = client.post("/api/files/prepare", headers=bearer(raw), json={})
    assert response.status_code == 429
    assert _code(response) == "service_token_concurrency_limit"
    assert response.json()["detail"]["in_flight"] == 1
    assert response.headers["Retry-After"] == "30"


def test_last_used_is_written_once_inside_the_resolution_window(client, db_session, account):
    row, raw = make_token(db_session, account)
    token_id = row.id
    client.get(_READ, headers=bearer(raw))
    first = db_session.get(ServiceToken, token_id, populate_existing=True).last_used_at
    assert first is not None
    client.get(_READ, headers=bearer(raw))
    second = db_session.get(ServiceToken, token_id, populate_existing=True).last_used_at
    assert second == first


def test_a_session_jwt_for_a_service_account_is_refused(client, account):
    from app.auth.direct_auth import create_access_token

    jwt = create_access_token(
        data={"sub": str(account.uuid), "type": "access"}, expires_delta=timedelta(minutes=5)
    )
    response = client.get("/api/users/me", headers={"Authorization": f"Bearer {jwt}"})
    assert response.status_code == 401


def test_optional_auth_routes_answer_a_token_as_anonymous(client, db_session, account):
    _row, raw = make_token(db_session, account)
    anonymous = client.get("/api/system/capabilities")
    with_token = client.get("/api/system/capabilities", headers=bearer(raw))
    assert with_token.status_code == anonymous.status_code == 200
    assert with_token.json() == anonymous.json()


def test_the_websocket_closes_4003_for_a_token(client, db_session, account):
    _row, raw = make_token(db_session, account)
    with pytest.raises(WebSocketDisconnect) as closed, client.websocket_connect("/api/ws") as ws:
        ws.send_json({"type": "authenticate", "token": raw})
        ws.receive_json()
    assert closed.value.code == 4003


class _RecordingVerifier:
    def __init__(self) -> None:
        self.seen: list[str] = []

    def verify(self, token, request):
        self.seen.append(token)
        return None


def test_no_external_verifier_ever_sees_a_service_token(client, db_session, account):
    verifier = _RecordingVerifier()
    provider_registry.register_verifier("saml", verifier)
    try:
        _row, raw = make_token(db_session, account)
        client.get(_READ, headers=bearer(raw))  # get_current_user
        client.get("/api/system/capabilities", headers=bearer(raw))  # optional auth
        with (
            pytest.raises(WebSocketDisconnect),
            client.websocket_connect("/api/ws") as ws,  # the handshake seam
        ):
            ws.send_json({"type": "authenticate", "token": raw})
            ws.receive_json()
    finally:
        provider_registry.unregister_verifier("saml")
    assert raw not in verifier.seen
    assert verifier.seen == []
