"""OIDC back-channel calls go through the same pinned, validated fetch as discovery (S2).

Discovery and JWKS fetches were pinned and validated (``allow_private=True``, cloud
metadata refused), but the token exchange, userinfo and end-session calls posted to URLs
from the same discovery document, or from the realm fallback built from
``server_url``/``internal_url``, through a bare ``httpx.AsyncClient``. A discovery
document, or its DNS, naming an instance-metadata address was followed.

``httpx.AsyncClient`` is replaced globally, so a request is recorded whichever module
builds the client.
"""

from __future__ import annotations

import asyncio
import socket
from typing import Any

import httpx
import pytest

from app.auth.oidc import claims as oidc_claims
from app.auth.oidc import flow as oidc_flow
from app.auth.oidc.config import OIDCConfig

METADATA = "http://169.254.169.254/latest/meta-data"
PUBLIC_ADDRESS = "93.184.216.34"


class _Response:
    def __init__(self, payload: dict[str, Any], status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self.text = ""

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self._payload


class _RecordingClient:
    """Stands in for ``httpx.AsyncClient``; records every request it is asked to send."""

    requests: list[dict[str, Any]] = []
    payload: dict[str, Any] = {}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    async def __aenter__(self) -> _RecordingClient:
        return self

    async def __aexit__(self, *exc_info: object) -> bool:
        return False

    async def request(self, method: str, url: str, **kwargs: Any) -> _Response:
        type(self).requests.append({"method": method, "url": url, **kwargs})
        return _Response(type(self).payload)

    async def get(self, url: str, **kwargs: Any) -> _Response:
        return await self.request("GET", url, **kwargs)

    async def post(self, url: str, **kwargs: Any) -> _Response:
        return await self.request("POST", url, **kwargs)


@pytest.fixture
def client(monkeypatch):
    _RecordingClient.requests = []
    _RecordingClient.payload = {}
    monkeypatch.setattr(httpx, "AsyncClient", _RecordingClient)

    def fake_getaddrinfo(host, port, *args, **kwargs):
        if str(host) != "idp.example":
            raise socket.gaierror(socket.EAI_NONAME, "test resolver: unknown host")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC_ADDRESS, int(port or 0)))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    return _RecordingClient


def _cfg(**kwargs: Any) -> OIDCConfig:
    base: dict[str, Any] = {
        "enabled": True,
        "server_url": "https://idp.example",
        "realm": "opentranscribe",
        "client_id": "opentranscribe-app",
        "client_secret": "secret",
        "callback_url": "https://app.example/login",
        "timeout": 5,
    }
    base.update(kwargs)
    return OIDCConfig(**base)


def _endpoints(monkeypatch, module, **urls: str) -> None:
    async def fake_resolve(cfg, internal=False):
        return {"authorization": "", "issuer": "", "certs": "", **urls}

    monkeypatch.setattr(module, "resolve_endpoints", fake_resolve)


def test_token_exchange_refuses_a_metadata_endpoint(client, monkeypatch):
    _endpoints(monkeypatch, oidc_flow, token=f"{METADATA}/token")

    tokens = asyncio.run(oidc_flow.exchange_code_for_tokens("code", cfg=_cfg()))

    assert tokens is None
    assert client.requests == [], "the client secret was posted to cloud metadata"


def test_federated_logout_refuses_a_metadata_endpoint(client, monkeypatch):
    _endpoints(monkeypatch, oidc_flow, logout=f"{METADATA}/logout")

    ok = asyncio.run(oidc_flow.call_federated_logout("refresh", cfg=_cfg()))

    assert ok is False
    assert client.requests == []


def test_userinfo_refuses_a_metadata_endpoint(client):
    roles = asyncio.run(
        oidc_claims._roles_from_userinfo("access", _cfg(), {"userinfo": f"{METADATA}/userinfo"})
    )

    assert roles == []
    assert client.requests == []


def test_realm_fallback_urls_are_validated_too(client):
    """No discovery URL: the token URL is built from ``internal_url`` and still checked."""
    cfg = _cfg(internal_url="http://169.254.169.254")

    tokens = asyncio.run(oidc_flow.exchange_code_for_tokens("code", cfg=cfg))

    assert tokens is None
    assert client.requests == []


def test_token_exchange_dials_the_validated_address(client, monkeypatch):
    """Control: an allowed IdP is still reached, pinned, with its own Host header."""
    _endpoints(monkeypatch, oidc_flow, token="https://idp.example/oauth/token")
    client.payload = {"access_token": "at", "id_token": "it"}

    tokens = asyncio.run(oidc_flow.exchange_code_for_tokens("code", cfg=_cfg()))

    assert tokens is not None
    assert tokens.access_token == "at"
    assert len(client.requests) == 1
    sent = client.requests[0]
    assert sent["method"] == "POST"
    assert sent["url"] == f"https://{PUBLIC_ADDRESS}/oauth/token"
    assert sent["headers"]["Host"] == "idp.example"
    assert sent["extensions"] == {"sni_hostname": "idp.example"}
    assert sent["follow_redirects"] is False
    assert sent["data"]["client_secret"] == "secret"
