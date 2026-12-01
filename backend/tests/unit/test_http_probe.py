"""backend/scripts/http_probe.py: the curl replacement every backend-image healthcheck runs.

The backend images ship no curl, so a probe that passed on a 503, or hung past Docker's
healthcheck timeout, would mark a broken API healthy or a starting one dead. Each case runs
against a real HTTP server on loopback; nothing is mocked.
"""

from __future__ import annotations

import socket
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

_BACKEND_DIR = Path(__file__).resolve().parents[2]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from scripts import http_probe

pytestmark = pytest.mark.unit

PROBE = _BACKEND_DIR / "scripts" / "http_probe.py"


# /slow holds its response until the test that requested it has its answer.
_RELEASE_SLOW = threading.Event()


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/slow":
            _RELEASE_SLOW.wait(timeout=30)
        status = {"/ok": 200, "/no-content": 204, "/redirect": 302, "/unready": 503}.get(
            self.path, 200 if self.path == "/slow" else 404
        )
        body = b"" if status == 204 else f"body of {self.path}".encode()
        self.send_response(status)
        if status == 302:
            self.send_header("Location", "/ok")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - base signature
        return


@pytest.fixture(scope="module")
def server() -> Iterator[str]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        httpd.server_close()


def _closed_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.mark.parametrize(
    ("path", "exit_code", "status"),
    [
        ("/ok", http_probe.EXIT_OK, 200),
        ("/no-content", http_probe.EXIT_OK, 204),
        ("/unready", http_probe.EXIT_HTTP_STATUS, 503),
        ("/missing", http_probe.EXIT_HTTP_STATUS, 404),
        ("/redirect", http_probe.EXIT_HTTP_STATUS, 302),
    ],
)
def test_only_a_2xx_status_passes(server: str, path: str, exit_code: int, status: int) -> None:
    code, got_status, body = http_probe.probe(server + path, 2, 4)
    assert (code, got_status) == (exit_code, status)
    assert body == (b"" if status == 204 else f"body of {path}".encode())


def test_a_closed_port_is_a_connect_failure() -> None:
    code, status, _ = http_probe.probe(f"http://127.0.0.1:{_closed_port()}/", 2, 4)
    assert (code, status) == (http_probe.EXIT_CONNECT, None)


def test_max_time_bounds_a_server_that_answers_too_slowly(server: str) -> None:
    """/slow answers 200 only once released, so only an enforced 0.5 s budget yields exit 28."""
    try:
        code, status, _ = http_probe.probe(server + "/slow", 2, 0.5)
    finally:
        _RELEASE_SLOW.set()
    assert (code, status) == (http_probe.EXIT_TIMEOUT, None)


@pytest.mark.parametrize("url", ["localhost:8080/health", "ftp://localhost/", "http://:80/"])
def test_a_malformed_url_is_rejected(url: str) -> None:
    assert http_probe.probe(url, 2, 4)[0] == http_probe.EXIT_BAD_URL


def test_cli_prints_status_and_body_and_returns_the_exit_code(
    server: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert http_probe.main(["--print-status", server + "/unready"]) == 22
    assert capsys.readouterr().out == "503\n"
    assert http_probe.main(["--print-status", f"http://127.0.0.1:{_closed_port()}/"]) == 7
    assert capsys.readouterr().out == "000\n"
    assert http_probe.main(["--print-body", server + "/ok"]) == 0
    assert capsys.readouterr().out == "body of /ok"


def test_runs_isolated_exactly_as_the_healthchecks_invoke_it(server: str) -> None:
    """`python3 -I` drops PYTHONPATH and the user site: the probe must need neither."""
    ok = subprocess.run(
        [sys.executable, "-I", str(PROBE), server + "/ok"], capture_output=True, timeout=30
    )
    unready = subprocess.run(
        [sys.executable, "-I", str(PROBE), server + "/unready"], capture_output=True, timeout=30
    )
    assert (ok.returncode, unready.returncode) == (0, 22), (ok.stderr, unready.stderr)
