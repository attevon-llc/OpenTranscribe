"""Replay recorded provider responses over a local HTTP server (plan section 16.2).

``ReplayServer`` answers like one LLM vendor from the files in
``tests/fixtures/llm_providers/<provider>/``: ``chat.json`` (non-streamed reply),
``stream.sse`` (raw stream bytes, with or without ``[DONE]`` as the vendor sends them),
``models.json`` (absent when the vendor has no list), ``error_401.json``, ``error_429.json`` and
``error_429.headers.json``. ``meta.json`` says whether the files are real captures
(``recorded: true``, written by the opt-in live test with ``--record``) or hand-built from the
vendor's documented shapes.

A real server on ``127.0.0.1:0`` is used rather than a patched HTTP library so the production
dial path (SSRF validation, the pinned session, retry adapter, httpx stream) runs unmodified;
only the address is local, which ``LLM_ALLOW_PRIVATE_ENDPOINTS`` permits. The server records
every request so a test asserts what was actually sent.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from dataclasses import field
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

FIXTURES = Path(__file__).parent / "llm_providers"


@dataclass(frozen=True)
class RecordedRequest:
    """One request the replay server received."""

    method: str
    path: str
    headers: dict[str, str]
    body: dict[str, Any] | None


@dataclass
class ReplayServer:
    """A vendor stand-in serving one provider's fixtures.

    Attributes:
        provider: Directory name under ``llm_providers``.
        expected_bearer: When set, a request without exactly ``Bearer <value>`` is answered
            with the vendor's 401 fixture (so a test proves the key reached the wire).
        mode: ``"ok"`` serves the happy fixtures; ``"429"`` answers every chat call with the
            vendor's rate-limit fixture and headers.
    """

    provider: str
    expected_bearer: str | None = None
    mode: str = "ok"
    requests: list[RecordedRequest] = field(default_factory=list)
    _httpd: ThreadingHTTPServer | None = None

    @property
    def directory(self) -> Path:
        """Where this provider's fixtures live."""
        return FIXTURES / self.provider

    def fixture_bytes(self, name: str) -> bytes | None:
        """A fixture file's bytes, or ``None`` when the vendor has no such response."""
        path = self.directory / name
        return path.read_bytes() if path.exists() else None

    def meta(self) -> dict[str, Any]:
        """The provenance record (``recorded``, sources) of this provider's fixtures."""
        loaded: dict[str, Any] = json.loads((self.directory / "meta.json").read_text())
        return loaded

    @property
    def url(self) -> str:
        """``http://127.0.0.1:<port>`` of the running server."""
        assert self._httpd is not None, "server not started"
        return f"http://127.0.0.1:{self._httpd.server_address[1]}"

    def chat_requests(self) -> list[RecordedRequest]:
        """The chat-completion POSTs received so far."""
        return [r for r in self.requests if r.path.endswith("/chat/completions")]

    def start(self) -> ReplayServer:
        """Bind a free port and serve in a daemon thread."""
        replay = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, status: int, body: bytes, content_type: str, extra: dict[str, str]):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                for key, value in extra.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)

            def _record(self, body: dict[str, Any] | None) -> None:
                headers = {k.lower(): v for k, v in self.headers.items()}
                replay.requests.append(RecordedRequest(self.command, self.path, headers, body))

            def _unauthorized(self) -> bool:
                if replay.expected_bearer is None:
                    return False
                if self.headers.get("Authorization") == f"Bearer {replay.expected_bearer}":
                    return False
                self._send(
                    401,
                    replay.fixture_bytes("error_401.json") or b"{}",
                    "application/json",
                    {},
                )
                return True

            def do_GET(self) -> None:
                self._record(None)
                if self._unauthorized():
                    return
                models = replay.fixture_bytes("models.json")
                if self.path.split("?")[0].endswith("/models") and models is not None:
                    self._send(200, models, "application/json", {})
                else:
                    self._send(404, b'{"error":{"message":"not found"}}', "application/json", {})

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                self._record(body)
                if self._unauthorized():
                    return
                if replay.mode == "429":
                    extra = json.loads(replay.fixture_bytes("error_429.headers.json") or b"{}")
                    self._send(
                        429,
                        replay.fixture_bytes("error_429.json") or b"{}",
                        "application/json",
                        extra,
                    )
                elif body.get("stream"):
                    self._send(
                        200,
                        replay.fixture_bytes("stream.sse") or b"",
                        "text/event-stream",
                        {"Cache-Control": "no-cache"},
                    )
                else:
                    self._send(
                        200, replay.fixture_bytes("chat.json") or b"{}", "application/json", {}
                    )

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - base-class signature
                return

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        """Shut the server down."""
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
