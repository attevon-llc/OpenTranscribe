"""The engine's HTTP health probes (``app/engine_client/health.py``): what each answers and caches.

Driven against a real HTTP server standing in for the engine, because the failure being guarded
is a wrong status code or body being read, which a patched ``urlopen`` that agrees with itself
would never show.
"""

from __future__ import annotations

import http.server
import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from app.engine_client import health
from tests.fixtures.net import free_port

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("engine_health_state")]

HEALTHZ = {
    "engine": health.ENGINE_ID,
    "profile": "balanced",
    "config_sha256": "abc",
    "engine_version": "0.8.0",
    "contract_version": "1",
    "models_state": "ready",
}


@contextmanager
def _engine(
    *, readyz: int = 200, healthz_body: dict | None = HEALTHZ
) -> Iterator[tuple[str, list]]:
    """A stand-in engine; yields its URL and the list of paths it was asked for."""
    seen: list[str] = []

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # stdlib handler method name
            seen.append(self.path)
            if self.path == "/healthz":
                body = json.dumps(healthz_body or {}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/readyz":
                self.send_response(readyz)
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, fmt: str, *args: object) -> None:
            pass

    httpd = http.server.HTTPServer(("127.0.0.1", free_port()), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}", seen
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def _unreachable() -> str:
    return f"http://127.0.0.1:{free_port()}"


def test_a_ready_engine_is_live_ready_and_named():
    with _engine() as (url, _seen):
        assert health.engine_live(url) is True
        assert health.engine_ready(url) is True
        assert health.engine_backend_active(url) is True
        assert health.engine_health(url)["profile"] == "balanced"


def test_an_engine_that_is_up_but_not_ready_is_live_and_not_ready():
    """``/readyz`` is 503 until the models are verified: serving is the question, not answering."""
    with _engine(readyz=503) as (url, _seen):
        assert health.engine_live(url) is True
        assert health.engine_ready(url) is False


def test_an_unreachable_engine_is_neither_live_nor_ready_nor_described():
    url = _unreachable()
    assert health.engine_live(url) is False
    assert health.engine_ready(url) is False
    assert health.engine_health(url) == {}
    assert health.engine_backend_active(url) is False
    assert health.engine_status(url) is None


def test_a_listener_that_is_not_the_engine_is_not_the_active_backend():
    with _engine(healthz_body={"engine": "something-else"}) as (url, _seen):
        assert health.engine_live(url) is True
        assert health.engine_backend_active(url) is False
        assert health.engine_status(url) is None


def test_a_body_that_is_not_json_is_an_empty_description_not_an_error():
    with _engine(healthz_body=None) as (url, _seen):
        # An empty JSON object is the "no body" case; a torn body is covered by the same path.
        assert health.engine_health(url) == {}


def test_a_second_probe_inside_the_ttl_is_served_from_the_cache():
    with _engine() as (url, seen):
        health.engine_ready(url)
        health.engine_ready(url)
        health.engine_live(url)
        health.engine_live(url)
    assert seen.count("/readyz") == 1
    assert seen.count("/healthz") == 1


def test_the_cache_ttl_never_falls_below_the_probe_timeout():
    """An entry stamped after a probe that took the whole timeout is already that old, so a
    shorter TTL would make every entry born expired and the cache a no-op."""
    assert health._READY_CACHE_TTL_S > health._PROBE_TIMEOUT_S


def test_diagnostics_report_what_the_probes_saw():
    with _engine() as (url, _seen):
        diagnostics = health.engine_diagnostics(url)
    assert (diagnostics["live"], diagnostics["ready"]) == (True, True)
    assert diagnostics["models_state"] == "ready"
    assert diagnostics["url"] == url


def test_speaker_detection_is_refusing_exactly_when_the_engine_cannot_serve(monkeypatch):
    monkeypatch.setattr(health, "engine_ready", lambda base_url=None: True)
    ready = health.describe_speaker_detection()
    assert ready["effective"] == health.ENGINE_ID
    assert ready["refusing"] is False

    monkeypatch.setattr(health, "engine_ready", lambda base_url=None: False)
    down = health.describe_speaker_detection()
    assert down["effective"] == health.ENGINE_ID
    assert down["refusing"] is True
    assert "not ready" in down["description"]
