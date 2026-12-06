"""``GET /admin/engine-roles``: per-role engine health and the tasks waiting on each role."""

from __future__ import annotations

import uuid
from unittest.mock import patch

import pytest
from fastapi import status

pytestmark = pytest.mark.unit

#: The engine's ``/healthz`` with per-role health (``ot-engine-server/src/role_health.rs``).
_HEALTHZ = {
    "state": "ready",
    "features": ["text.embed", "text.pii"],
    "roles": {
        "text.embed": {
            "state": "degraded",
            "reason": "embed-minilm-l6: out_of_memory: no room after eviction",
            "retryable": True,
            "models": ["embed-minilm-l6"],
        },
        "text.pii": {"state": "ready", "reason": None, "retryable": True, "models": []},
    },
}


def _waiting_row(db_session, user) -> None:
    from app.models.media import Task

    db_session.add(
        Task(
            id=f"task-er-{uuid.uuid4()}",
            user_id=user.id,
            task_type="search_indexing",
            status="waiting",
            error_message=(
                "Waiting for search embeddings: the engine has not loaded it yet "
                "[text.embed/not_ready]"
            ),
        )
    )
    db_session.commit()


def test_admin_sees_each_role_and_its_waiting_work(
    client, admin_token_headers, admin_user, db_session
):
    _waiting_row(db_session, admin_user)

    with patch("app.transcription.diar_sidecar_status.sidecar_status", return_value=_HEALTHZ):
        response = client.get("/api/admin/engine-roles", headers=admin_token_headers)

    assert response.status_code == status.HTTP_200_OK
    roles = {r["role"]: r for r in response.json()["roles"]}
    embed = roles["text.embed"]
    assert embed["ready"] is False
    assert embed["state"] == "degraded"
    assert embed["state_display"] == "Degraded"
    assert embed["detail"] == "embed-minilm-l6: out_of_memory: no room after eviction"
    assert embed["waiting"] >= 1
    assert embed["label"] == "search embeddings"
    assert roles["text.pii"]["ready"] is True
    assert roles["text.rerank"]["state"] == "not_served"


def test_engine_down_reads_unreachable(client, admin_token_headers):
    with patch("app.transcription.diar_sidecar_status.sidecar_status", return_value={}):
        response = client.get("/api/admin/engine-roles", headers=admin_token_headers)

    assert response.status_code == status.HTTP_200_OK
    states = {r["state_display"] for r in response.json()["roles"]}
    assert states == {"Engine unreachable"}


def test_plain_user_is_refused(client, user_token_headers):
    response = client.get("/api/admin/engine-roles", headers=user_token_headers)
    assert response.status_code == status.HTTP_403_FORBIDDEN
