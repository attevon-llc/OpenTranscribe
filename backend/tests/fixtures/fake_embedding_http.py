"""A fake engine HTTP listener for ``/info`` and ``/v1/embeddings`` (TEI-compatible).

The real ``RemoteEmbeddingProvider`` talks to it over a real socket, so a probe test exercises
the adapter's request building, retries and error text exactly as production does. It answers
either with vectors of the requested dimension or with a scripted refusal, as the engine
did in a failed integration run (``503 unavailable: loading embed-minilm-l6: out of device memory``).
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer


class FakeEmbeddingServer:
    """Records the ``model`` of each embeddings call; answers per ``refusal``."""

    def __init__(self, model_id: str, dimension: int, refusal: tuple[int, str] | None = None):
        self.model_id = model_id
        self.dimension = dimension
        self.refusal = refusal
        self.requested_models: list[str] = []
        self.url = ""


@contextmanager
def serve_embeddings(server: FakeEmbeddingServer) -> Iterator[FakeEmbeddingServer]:
    """Run ``server`` on a free loopback port; ``server.url`` is its base URL."""

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: object) -> None:
            payload = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self) -> None:
            self._send(200, {"model_id": server.model_id, "max_client_batch_size": 32})

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            server.requested_models.append(body["model"])
            if server.refusal:
                self._send(server.refusal[0], {"error": server.refusal[1]})
                return
            data = [
                {"index": i, "embedding": [0.1] * server.dimension}
                for i, _ in enumerate(body["input"])
            ]
            self._send(200, {"data": data})

        def log_message(self, *_args: object) -> None:
            """Keep the test output clean."""

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.url = f"http://127.0.0.1:{httpd.server_port}"
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
