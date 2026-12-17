"""A watch source connects to the address its host was validated at (DNS rebinding).

``create_client`` validates the S3 endpoint host or SMB server, but boto3 and smbprotocol used
to resolve the name again when they connected, so a hostname that answered a public address to
the check and ``169.254.169.254`` to the connection reached the metadata service. The name
here (``rebind.test``) resolves nowhere, so a request only arrives if it was sent to the
validated address. The S3 test drives the real boto3 client against a real local HTTP server;
the SMB test replaces smbclient and records which host it is given.
"""

from __future__ import annotations

import http.server
import sys
import threading
from types import SimpleNamespace
from typing import Any
from typing import ClassVar

import pytest

from app.core.config import settings
from app.services.watch_sources import base
from app.services.watch_sources.s3_client import S3WatchClient
from app.services.watch_sources.smb_client import SMBWatchClient
from app.utils import url_validation

pytestmark = pytest.mark.unit

HOSTNAME = "rebind.test"


class _Handler(http.server.BaseHTTPRequestHandler):
    seen: ClassVar[list[dict[str, str]]]

    def do_HEAD(self) -> None:
        self.seen.append(
            {"path": self.path, "host": self.headers["Host"], "auth": self.headers["Authorization"]}
        )
        self.send_response(200)
        self.end_headers()

    def log_message(self, *_args: Any) -> None:
        return


@pytest.fixture
def s3_server():
    class Handler(_Handler):
        seen: ClassVar[list[dict[str, str]]] = []

    handler = Handler
    server = http.server.HTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1], handler.seen
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _validated_as(monkeypatch, address: str | None) -> None:
    """The guard's resolver answers ``address`` for every host (``None`` = refuse it)."""
    monkeypatch.setattr(settings, "WATCH_ALLOW_PRIVATE_ENDPOINTS", True)
    monkeypatch.setattr(
        url_validation,
        "resolve_public_addresses",
        lambda url, allow_private=False: ([address], "") if address else ([], "blocked"),
    )


def _s3(port: int) -> S3WatchClient:
    return S3WatchClient(
        endpoint_url=f"http://{HOSTNAME}:{port}",
        bucket="media",
        region="us-east-1",
        access_key_id="key",
        secret_key="secret",
        use_ssl=False,
    )


def test_s3_connects_to_the_validated_address_and_keeps_the_signed_host(monkeypatch, s3_server):
    port, seen = s3_server
    _validated_as(monkeypatch, "127.0.0.1")

    ok, message = _s3(port).test_connection()

    assert ok, message
    assert seen[0]["host"] == f"{HOSTNAME}:{port}", "the signed Host header must survive"
    assert "SignedHeaders=" in seen[0]["auth"] and "host" in seen[0]["auth"]


def test_s3_refuses_a_host_that_stops_validating_after_the_client_was_built(monkeypatch, s3_server):
    port, seen = s3_server
    _validated_as(monkeypatch, "127.0.0.1")
    client = _s3(port)
    client._client()  # built while the host still validated
    _validated_as(monkeypatch, None)  # then the name is rebound to a refused address

    ok, message = client.test_connection()

    assert ok is False and "ValueError" in message
    assert seen == [], "no request may leave for a host the guard now refuses"


def test_s3_without_an_endpoint_is_not_hooked(monkeypatch):
    """The AWS default endpoint is not a configured target, so no per-request lookup is added."""
    _validated_as(monkeypatch, None)
    client = S3WatchClient(endpoint_url=None, bucket="b", access_key_id="k", secret_key="s")
    request = SimpleNamespace(url="https://s3.amazonaws.com/b", headers={})

    client._client().meta.events.emit("before-send.s3.HeadBucket", request=request)

    assert request.url == "https://s3.amazonaws.com/b" and request.headers == {}


class _FakeSmbclient:
    def __init__(self) -> None:
        self.sessions: list[str] = []
        self.paths: list[str] = []

    def register_session(self, server: str, **_kwargs: Any) -> None:
        self.sessions.append(server)

    def walk(self, base_path: str):
        self.paths.append(base_path)
        yield base_path, [], ["clip.mp3"]

    def stat(self, path: str):
        self.paths.append(path)
        return SimpleNamespace(st_mtime=1.0, st_size=3)

    def listdir(self, path: str) -> list[str]:
        self.paths.append(path)
        return []


@pytest.fixture
def smbclient(monkeypatch) -> _FakeSmbclient:
    fake = _FakeSmbclient()
    monkeypatch.setitem(sys.modules, "smbclient", fake)
    return fake


def _smb_source() -> Any:
    return SimpleNamespace(
        source_type="smb",
        smb_server=HOSTNAME,
        smb_share="share",
        smb_path="/",
        smb_username="u",
        encrypted_smb_password=None,
        smb_domain=None,
        smb_port=445,
    )


def _dialled(source: Any) -> str:
    client = base.create_client(source)
    assert isinstance(client, SMBWatchClient)
    return client._host


def test_smb_dials_the_validated_address_and_keeps_the_name_in_stored_paths(monkeypatch, smbclient):
    _validated_as(monkeypatch, "10.0.0.5")

    client = base.create_client(_smb_source())
    files = client.list_files()

    assert smbclient.sessions == ["10.0.0.5"]
    assert all(p.startswith("\\\\10.0.0.5\\share") for p in smbclient.paths), smbclient.paths
    assert [f.path for f in files] == [f"\\\\{HOSTNAME}\\share\\clip.mp3"], (
        "the dedup key keeps the configured name, so a changed address re-imports nothing"
    )


def test_smb_ip_literal_and_ipv6_targets_are_left_as_given(monkeypatch, smbclient):
    _validated_as(monkeypatch, "fd12:3456::10")

    assert _dialled(_smb_source()) == HOSTNAME, "an IPv6 cannot be spelled in a UNC"
    source = _smb_source()
    source.smb_server = "192.168.1.10"
    assert _dialled(source) == "192.168.1.10"
