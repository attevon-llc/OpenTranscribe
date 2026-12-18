"""The JSON frames ``/ws`` sends to the SPA: exact keys and values, pinned.

``frontend/src/stores/websocket`` reads these keys by name, so a rename here breaks the
browser without any Python test noticing. Each frame is compared whole, never by one key.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.api.websockets.connection_manager as connection_manager_websockets
import app.api.websockets.endpoint as endpoint_websockets
import app.api.websockets.handshake as handshake_websockets
import app.api.websockets.redis_bridge as redis_bridge_websockets
from app.services.notifications import ws_admission


def _sent(socket: AsyncMock) -> list[dict]:
    return [json.loads(call.args[0]) for call in socket.send_text.call_args_list]


async def _publish(manager: connection_manager_websockets.ConnectionManager, event: dict) -> None:
    await redis_bridge_websockets._dispatch_notification(
        {"type": "message", "data": json.dumps(event)}
    )
    await manager.flush()


@pytest.fixture
def manager(monkeypatch: pytest.MonkeyPatch) -> connection_manager_websockets.ConnectionManager:
    fresh = connection_manager_websockets.ConnectionManager()
    monkeypatch.setattr(connection_manager_websockets, "manager", fresh)
    return fresh


def test_a_personal_notification_is_a_type_and_data_frame(manager) -> None:
    mine, theirs = AsyncMock(), AsyncMock()
    manager.connect(mine, 1)
    manager.connect(theirs, 2)

    asyncio.run(
        _publish(manager, {"user_id": 1, "type": "file_status", "data": {"file_id": "f-1"}})
    )

    assert _sent(mine) == [{"type": "file_status", "data": {"file_id": "f-1"}}]
    assert _sent(theirs) == []


def test_a_broadcast_reaches_every_socket_with_the_same_frame(manager) -> None:
    one, two = AsyncMock(), AsyncMock()
    manager.connect(one, 1)
    manager.connect(two, 2)

    asyncio.run(_publish(manager, {"broadcast": True, "type": "notice", "data": {"n": 3}}))

    expected = [{"type": "notice", "data": {"n": 3}}]
    assert _sent(one) == expected
    assert _sent(two) == expected


def test_an_admin_only_frame_reaches_admin_sockets_only(manager) -> None:
    admin, user = AsyncMock(), AsyncMock()
    manager.connect(admin, 1, host_telemetry=True)
    manager.connect(user, 2)

    asyncio.run(_publish(manager, {"admin_only": True, "type": "gpu_stats_update", "data": [1]}))

    assert _sent(admin) == [{"type": "gpu_stats_update", "data": [1]}]
    assert _sent(user) == []


def test_the_socket_greets_then_echoes_and_ignores_authenticate(monkeypatch, manager) -> None:
    user = SimpleNamespace(id=7, uuid="u-7", role="user", is_superuser=False)

    async def _authenticated(_websocket):
        return user, None

    monkeypatch.setattr(handshake_websockets, "authenticate_handshake", _authenticated)
    monkeypatch.setattr(redis_bridge_websockets, "setup_redis", lambda: None)
    monkeypatch.setattr(ws_admission, "handshake_allowed", AsyncMock(return_value=True))
    app = FastAPI()
    app.add_api_websocket_route("/ws", endpoint_websockets.websocket_endpoint)

    with TestClient(app) as client, client.websocket_connect("/ws") as socket:
        assert json.loads(socket.receive_text()) == {
            "type": "connection_established",
            "message": "Connected to WebSocket server",
        }
        socket.send_text(json.dumps({"type": "authenticate", "token": "ignored"}))
        socket.send_text("ping")
        assert json.loads(socket.receive_text()) == {"type": "echo", "data": "ping"}
