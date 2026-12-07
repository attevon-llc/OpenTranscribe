"""``/admin/stats`` and ``/system/stats`` must describe speaker detection identically.

Both endpoints call the same ``describe_speaker_detection()`` (``app/engine_client/health.py``)
for the diarization panel. This pins the agreement down at the HTTP response level, not just
at the unit level, where an import mistake in one endpoint could reintroduce a second
implementation without either module-level suite noticing. The engine is the only local
detector, so the panels report one backend and whether it can serve right now (``refusing``).
"""

from __future__ import annotations

import contextlib
import http.server
import threading
from collections.abc import Iterator

import pytest
from fastapi import status

from app.engine_client.health import DIARIZATION_MODEL_NAME
from app.engine_client.health import ENGINE_ID
from tests.fixtures.net import free_port

pytestmark = pytest.mark.xdist_group("engine_health_state")


@pytest.fixture(autouse=True)
def _clear_probe_cache():
    from tests.state_resets import reset_readiness_cache

    reset_readiness_cache()
    yield
    reset_readiness_cache()


@contextlib.contextmanager
def _engine_answering(readyz: int) -> Iterator[str]:
    """A real HTTP stand-in for the engine: ``/healthz`` 200, ``/readyz`` *readyz*."""

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # stdlib handler method name
            self.send_response(200 if self.path == "/healthz" else readyz)
            self.end_headers()

        def log_message(self, fmt: str, *args: object) -> None:
            pass

    httpd = http.server.HTTPServer(("127.0.0.1", free_port()), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}"
    finally:
        with contextlib.suppress(Exception):
            httpd.shutdown()
            httpd.server_close()


def _diarization_panels(client, admin_token_headers, user_token_headers):
    admin_resp = client.get("/api/admin/stats", headers=admin_token_headers)
    system_resp = client.get("/api/system/stats", headers=user_token_headers)
    assert admin_resp.status_code == status.HTTP_200_OK
    assert system_resp.status_code == status.HTTP_200_OK
    return admin_resp.json()["models"]["diarization"], system_resp.json()["models"]["diarization"]


def test_admin_and_system_stats_agree_when_the_engine_is_unreachable(
    client, admin_token_headers, user_token_headers, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr("app.engine_client.health._DEFAULT_URL", f"http://127.0.0.1:{free_port()}")

    admin_diar, system_diar = _diarization_panels(client, admin_token_headers, user_token_headers)

    for panel in (admin_diar, system_diar):
        assert panel["name"] == DIARIZATION_MODEL_NAME
        assert panel["effective_backend"] == ENGINE_ID
        assert panel["refusing"] is True
    assert admin_diar["description"] == system_diar["description"]
    assert "not ready" in admin_diar["description"]
    assert admin_diar["engine"]["live"] is False
    assert admin_diar["engine"]["ready"] is False


def test_admin_and_system_stats_agree_when_the_engine_is_ready(
    client, admin_token_headers, user_token_headers, monkeypatch: pytest.MonkeyPatch
):
    with _engine_answering(readyz=200) as url:
        monkeypatch.setattr("app.engine_client.health._DEFAULT_URL", url)

        admin_diar, system_diar = _diarization_panels(
            client, admin_token_headers, user_token_headers
        )

    for panel in (admin_diar, system_diar):
        assert panel["effective_backend"] == ENGINE_ID
        assert panel["refusing"] is False
    assert admin_diar["description"] == system_diar["description"]
    assert admin_diar["engine"]["ready"] is True
