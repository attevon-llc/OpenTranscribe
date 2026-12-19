"""Shared JSON request handler base for the mock ASR and mock LLM servers.

Both servers run as a bare script (on the host and in a container where this file
is mounted beside them), so they import it as a sibling module.
"""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler


class JsonHandler(BaseHTTPRequestHandler):
    """Request handler with a quiet stdout log and a JSON response helper."""

    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt: str, *args: object) -> None:  # quieter console
        """Print request log lines to stdout instead of stderr."""
        print(f'  {self.address_string()} {fmt % args}')

    def _json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        """Reject GET unless a subclass serves it."""
        self._json({'error': 'method not allowed'}, 405)

    def do_POST(self) -> None:
        """Reject POST unless a subclass serves it."""
        self._json({'error': 'method not allowed'}, 405)
