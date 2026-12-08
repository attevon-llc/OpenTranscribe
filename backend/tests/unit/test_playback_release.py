"""A viewer who leaves releases their playback session, so the engine's slots do not stay taken.

DEFECT THIS CATCHES: the engine holds a session's transcode job until ``playback.session_idle_s``
after the last request, and nothing ended it when the viewer left the page, so the few slots
(``playback.max_sessions``) filled with sessions nobody watched and later viewers got
``playback_busy``. ``POST /files/{uuid}/hls/{token}/release`` is what the page sends when it
leaves; it ends that one session at the engine, and nothing else.
"""

from __future__ import annotations

import time
import uuid

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.endpoints.files import playback as playback_routes
from app.engine_client import playback as engine_playback
from app.services.playback import tokens

pytestmark = pytest.mark.unit

FILE_UUID = str(uuid.uuid4())
SESSION_ID = str(uuid.uuid4())


def _token(**fields) -> str:
    base = {
        "file_uuid": FILE_UUID,
        "user_id": 7,
        "owner_id": 7,
        "org_id": None,
        "session_id": SESSION_ID,
        "route": "transcode",
        "audio_stream_index": None,
        "max_height": 720,
        "expires_at": int(time.time()) + 600,
        "segment_count": 10,
    }
    return tokens.issue(tokens.PlaybackToken(**{**base, **fields}))


@pytest.fixture
def engine_calls(monkeypatch) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def _handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(204)

    monkeypatch.setattr(
        engine_playback,
        "_control_client",
        lambda: httpx.Client(transport=httpx.MockTransport(_handle)),
    )
    monkeypatch.setattr(
        engine_playback, "engine_auth_headers", lambda: {"Authorization": "Bearer test-secret"}
    )
    return seen


@pytest.fixture
def api() -> TestClient:
    app = FastAPI()
    app.include_router(playback_routes.router, prefix="/files")
    return TestClient(app)


def test_releasing_a_session_ends_that_session_at_the_engine(api, engine_calls):
    response = api.post(f"/files/{FILE_UUID}/hls/{_token()}/release")

    assert response.status_code == 204
    assert [(r.method, r.url.path) for r in engine_calls] == [
        ("DELETE", f"/v1/playback/sessions/{SESSION_ID}")
    ]
    assert engine_calls[0].headers["authorization"] == "Bearer test-secret"


def test_releasing_a_stored_pre_render_session_never_asks_the_engine(api, engine_calls):
    token = _token(source=tokens.SOURCE_STORED)

    response = api.post(f"/files/{FILE_UUID}/hls/{token}/release")

    assert response.status_code == 204
    assert engine_calls == []


@pytest.mark.parametrize(
    "path",
    [
        f"/files/{FILE_UUID}/hls/not-a-token/release",
        f"/files/{uuid.uuid4()}/hls/TOKEN/release",
        "/files/not-a-uuid/hls/TOKEN/release",
    ],
    ids=["forged", "another-file", "bad-uuid"],
)
def test_a_token_that_is_not_for_this_file_releases_nothing(api, engine_calls, path):
    response = api.post(path.replace("TOKEN", _token()))

    assert response.status_code == 404
    assert response.json() == {"detail": "Not found"}
    assert engine_calls == []


def test_an_expired_token_releases_nothing_and_looks_like_any_bad_token(api, engine_calls):
    token = _token(expires_at=int(time.time()) - 1)

    response = api.post(f"/files/{FILE_UUID}/hls/{token}/release")

    assert response.status_code == 404
    assert response.json() == {"detail": "Not found"}
    assert engine_calls == []


def test_an_engine_that_is_down_does_not_fail_the_release(api, monkeypatch):
    def _down(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    monkeypatch.setattr(
        engine_playback,
        "_control_client",
        lambda: httpx.Client(transport=httpx.MockTransport(_down)),
    )
    monkeypatch.setattr(engine_playback, "engine_auth_headers", dict)

    assert api.post(f"/files/{FILE_UUID}/hls/{_token()}/release").status_code == 204
