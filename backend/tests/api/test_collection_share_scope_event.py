"""Sharing or unsharing a collection tells the engines to re-validate (issue #69).

A share changes which profiles its recipients may match a live voice against. The event is
published after the change has committed, only when it succeeded, and names the sharer by HMAC.
Needs Postgres; Redis is a recorder.
"""

from __future__ import annotations

import json

import pytest

from app.engine_client.request_builder import fairness_key
from app.services.live import voiceprint_events as events
from tests.api.test_media_collections import _make_collection
from tests.api.test_media_collections import _make_share

pytestmark = pytest.mark.unit


class _Redis:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def publish(self, channel: str, payload: str) -> int:
        if channel == events.CHANNEL:
            self.events.append(json.loads(payload))
        return 1


@pytest.fixture
def published(monkeypatch) -> list[dict]:
    fake = _Redis()
    monkeypatch.setattr(events, "get_request_redis", lambda: fake)
    monkeypatch.setattr(events, "engine_secret", lambda: "secret")
    return fake.events


def test_creating_a_share_publishes_one_scope_changed_naming_the_sharer(
    client, user_token_headers, normal_user, other_user, db_session, published
):
    col = _make_collection(db_session, normal_user)

    response = client.post(
        f"/api/collections/{col.uuid}/shares",
        headers=user_token_headers,
        json={"target_type": "user", "target_uuid": str(other_user.uuid), "permission": "viewer"},
    )

    assert response.status_code == 201
    assert [e["op"] for e in published] == ["scope_changed"]
    assert published[0]["owner"] == fairness_key("secret", str(normal_user.uuid)).hex()


def test_deleting_a_share_publishes_one_scope_changed(
    client, user_token_headers, normal_user, other_user, db_session, published
):
    col = _make_collection(db_session, normal_user)
    share = _make_share(db_session, col, normal_user, target_user=other_user)

    response = client.delete(
        f"/api/collections/{col.uuid}/shares/{share.uuid}", headers=user_token_headers
    )

    assert response.status_code == 204
    assert [e["op"] for e in published] == ["scope_changed"]


def test_a_refused_share_publishes_nothing(
    client, other_user_auth_headers, normal_user, other_user, db_session, published
):
    col = _make_collection(db_session, normal_user)

    response = client.post(
        f"/api/collections/{col.uuid}/shares",
        headers=other_user_auth_headers,
        json={"target_type": "user", "target_uuid": str(other_user.uuid), "permission": "viewer"},
    )

    assert response.status_code == 403
    assert published == []
