"""``grpc_target`` derives the engine's gRPC address from its HTTP base URL."""

from __future__ import annotations

import pytest

from app.engine_client import admin_status

pytestmark = pytest.mark.unit


def test_the_target_is_the_http_host_on_the_grpc_port(monkeypatch):
    monkeypatch.delenv(admin_status.GRPC_PORT_ENV, raising=False)
    assert admin_status.grpc_target("http://ot-engine:8710") == "ot-engine:8711"
