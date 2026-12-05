"""The internal secret on HTTP calls to the engine: present when configured, absent otherwise, never logged."""

from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler
from http.server import HTTPServer
from pathlib import Path

import pytest

from app.engine_client import http_auth
from app.engine_client.http_auth import EngineSecretError
from app.engine_client.http_auth import engine_auth_headers
from app.transcription import diar_sidecar_status
from app.transcription.diarizer_native import post_json
from tests.fixtures.net import free_port

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("diar_native_state")]

SECRET = "s3cr3t-value-0123456789abcdef"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv(http_auth.AUTH_FILE_ENV, raising=False)
    http_auth._read.cache_clear()
    diar_sidecar_status._ready_cache.clear()
    diar_sidecar_status._status_cache.clear()
    yield
    http_auth._read.cache_clear()


@pytest.fixture
def secret_file(tmp_path: Path, monkeypatch) -> Path:
    path = tmp_path / "ot_engine_internal_secret"
    path.write_text(SECRET + "\n", encoding="utf-8")
    monkeypatch.setenv(http_auth.AUTH_FILE_ENV, str(path))
    return path


class _Recorder(BaseHTTPRequestHandler):
    seen: list[tuple[str, str | None]] = []
    body: dict = {}

    def _answer(self) -> None:
        type(self).seen.append((self.path, self.headers.get("Authorization")))
        raw = json.dumps(type(self).body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_GET = _answer  # noqa: N815 - http.server's handler naming

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self._answer()

    def log_message(self, *_args) -> None:
        return


@pytest.fixture
def server():
    handler = type("H", (_Recorder,), {"seen": [], "body": {"ok": True}})
    httpd = HTTPServer(("127.0.0.1", free_port()), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield handler, f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()
    thread.join(timeout=5)


def test_the_header_is_present_when_the_variable_is_set_and_absent_otherwise(secret_file):
    assert engine_auth_headers() == {"Authorization": f"Bearer {SECRET}"}


def test_no_variable_means_no_header():
    assert engine_auth_headers() == {}


def test_the_secret_is_read_from_the_file_once(secret_file):
    assert engine_auth_headers() == engine_auth_headers()
    secret_file.write_text("rotated\n", encoding="utf-8")
    assert engine_auth_headers()["Authorization"] == f"Bearer {SECRET}", "cached for the process"


@pytest.mark.parametrize("content", ["", "  \n"])
def test_an_empty_or_missing_file_fails_loudly_without_the_secret(tmp_path, monkeypatch, content):
    path = tmp_path / "nope"
    monkeypatch.setenv(http_auth.AUTH_FILE_ENV, str(path))
    with pytest.raises(EngineSecretError) as missing:
        engine_auth_headers()
    assert str(path) in str(missing.value)
    path.write_text(content, encoding="utf-8")
    with pytest.raises(EngineSecretError, match="empty"):
        engine_auth_headers()
    path.write_text(SECRET, encoding="utf-8")
    assert engine_auth_headers(), "a failure is not cached: the file may appear later"


def test_the_secret_never_appears_in_a_log_record_or_an_error(secret_file, caplog, server):
    handler, url = server
    caplog.set_level(logging.DEBUG)
    post_json(f"{url}/diarize", {"wav_path": "/x.wav"}, timeout=5)
    diar_sidecar_status.sidecar_status(url)
    diar_sidecar_status.sidecar_ready(url)
    assert handler.seen, "premise: the calls reached the server"
    assert SECRET not in caplog.text
    assert all(SECRET not in repr(r.__dict__) for r in caplog.records)
    secret_file.unlink()
    http_auth._read.cache_clear()
    with pytest.raises(EngineSecretError) as err:
        engine_auth_headers()
    assert SECRET not in str(err.value)


def test_post_json_sends_the_bearer_when_configured_and_nothing_otherwise(server, monkeypatch):
    handler, url = server
    post_json(f"{url}/embed_window", {"samples_b64": ""}, timeout=5)
    assert handler.seen[-1] == ("/embed_window", None)

    monkeypatch.setenv(http_auth.AUTH_FILE_ENV, "/dev/null")
    with pytest.raises(EngineSecretError):
        post_json(f"{url}/embed_window", {}, timeout=5)


def test_post_json_and_the_probes_carry_the_same_header(secret_file, server):
    handler, url = server
    post_json(f"{url}/diarize", {}, timeout=5)
    diar_sidecar_status.sidecar_status(url)
    assert diar_sidecar_status.sidecar_healthy(url) is True
    assert diar_sidecar_status.sidecar_ready(url) is True
    assert {p for p, _ in handler.seen} == {"/diarize", "/healthz", "/readyz"}
    assert {h for _, h in handler.seen} == {f"Bearer {SECRET}"}
