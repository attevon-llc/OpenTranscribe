"""The gRPC address of a running engine, derived from its HTTP base URL."""

from __future__ import annotations

from urllib.parse import urlsplit

from app.core.env import env_str

#: ``server.grpc_bind``'s port (engine.proto, ``[server]`` of the engine config). Not published.
GRPC_PORT_ENV = "OT_ENGINE_GRPC_PORT"
DEFAULT_GRPC_PORT = 8711


def grpc_target(base_url: str) -> str:
    """``host:port`` of the engine's gRPC listener, from its HTTP base URL (same host)."""
    host = urlsplit(base_url).hostname or "ot-engine"
    return f"{host}:{env_str(GRPC_PORT_ENV, str(DEFAULT_GRPC_PORT))}"
