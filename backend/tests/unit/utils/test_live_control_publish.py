"""A revocation also reaches the engine's ``live_control`` channel (plan section 3.3).

The engine parses exactly ``{"v": 1, "sid": ...}`` and ``{"v": 1, "sub": ...}``; a user-wide
revocation and a single-token logout both end that user's live sockets, because a live token is
not tied to the access token. Needs no database.
"""

from __future__ import annotations

import json

import pytest

from app.utils import websocket_notify

pytestmark = pytest.mark.unit

USER_UUID = "0190c9a2-0000-7000-8000-000000000001"
SESSION_UUID = "0190c9a2-0000-7000-8000-0000000000aa"


class _Redis:
    def __init__(self, *, fail: bool = False) -> None:
        self.published: list[tuple[str, dict]] = []
        self._fail = fail

    def publish(self, channel: str, payload: str) -> int:
        if self._fail:
            raise websocket_notify.RedisError("down")
        self.published.append((channel, json.loads(payload)))
        return 1


@pytest.fixture
def redis(monkeypatch):
    fake = _Redis()
    monkeypatch.setattr(websocket_notify, "get_request_redis", lambda: fake)
    return fake


def _live(redis: _Redis) -> list[dict]:
    return [payload for channel, payload in redis.published if channel == "live_control"]


def test_a_session_revocation_names_the_session(redis):
    assert websocket_notify.publish_live_session_revocation(SESSION_UUID) is True

    assert redis.published == [("live_control", {"v": 1, "sid": SESSION_UUID})]


def test_a_user_wide_revocation_ends_the_users_live_sockets(redis):
    assert websocket_notify.publish_session_revocation(USER_UUID, 7) is True

    assert _live(redis) == [{"v": 1, "sub": USER_UUID}]


def test_a_single_token_logout_ends_the_users_live_sockets(redis):
    assert websocket_notify.publish_token_revocation(USER_UUID, "token-a") is True

    assert _live(redis) == [{"v": 1, "sub": USER_UUID}]


def test_a_failed_publish_is_reported_not_raised(monkeypatch):
    monkeypatch.setattr(websocket_notify, "get_request_redis", lambda: _Redis(fail=True))

    assert websocket_notify.publish_live_session_revocation(SESSION_UUID) is False
