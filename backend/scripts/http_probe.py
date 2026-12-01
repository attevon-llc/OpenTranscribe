#!/usr/bin/env python3
"""HTTP probe for container healthchecks, in place of curl (standard library only).

The backend images ship no curl, so every healthcheck and ``docker exec`` probe against a
backend-image container (API, Celery workers, Flower, the diar-native sidecar) runs this
instead::

    python3 -I /app/scripts/http_probe.py [--connect-timeout S] [--max-time S]
        [--print-body] [--print-status] URL

It behaves like ``curl -sf --connect-timeout 2 --max-time 4``, with one deliberate difference:
any status outside 2xx fails, including a redirect, because a healthcheck that answers with a
redirect is not the endpoint it was pointed at. Exit codes follow curl's, so callers that
already branch on them keep working: 0 success, 3 malformed URL, 7 connection failed, 22 HTTP
status outside 2xx, 28 timed out.

``--connect-timeout`` bounds the TCP connect; ``--max-time`` bounds the whole exchange. Failing
fast matters: Docker kills a probe that outlives the healthcheck ``timeout`` with exit -1, and
compose's dependency tracking mishandles that exit during ``start_period``.
"""

from __future__ import annotations

import argparse
import http.client
import socket
import sys
import time
import urllib.parse

EXIT_OK = 0
EXIT_BAD_URL = 3
EXIT_CONNECT = 7
EXIT_HTTP_STATUS = 22
EXIT_TIMEOUT = 28

_READ_CHUNK = 65536


def _remaining(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("--max-time budget exhausted")
    return left


def _read_chunk(response: http.client.HTTPResponse, sock: socket.socket, deadline: float) -> bytes:
    # A fully read response closes the connection's socket (always, for an HTTP/1.0 server).
    if response.isclosed():
        return b""
    sock.settimeout(_remaining(deadline))
    return response.read(_READ_CHUNK)


def probe(url: str, connect_timeout: float, max_time: float) -> tuple[int, int | None, bytes]:
    """GET ``url`` within the two time budgets.

    Args:
        url: An ``http://`` or ``https://`` URL.
        connect_timeout: Seconds allowed for the TCP connect.
        max_time: Seconds allowed for the whole request, connect included.

    Returns:
        ``(exit_code, status, body)``. ``status`` is None when no response arrived.
    """
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return EXIT_BAD_URL, None, b""
    try:
        port = parts.port
    except ValueError:
        return EXIT_BAD_URL, None, b""
    deadline = time.monotonic() + max_time
    conn_cls = (
        http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    )
    conn = conn_cls(parts.hostname, port, timeout=min(connect_timeout, max_time))
    path = urllib.parse.urlunsplit(("", "", parts.path or "/", parts.query, ""))
    try:
        try:
            conn.connect()
        except TimeoutError:
            return EXIT_TIMEOUT, None, b""
        except OSError:
            return EXIT_CONNECT, None, b""
        sock = conn.sock
        if sock is None:
            return EXIT_CONNECT, None, b""
        try:
            sock.settimeout(_remaining(deadline))
            conn.request("GET", path, headers={"User-Agent": "opentranscribe-http-probe"})
            sock.settimeout(_remaining(deadline))
            response = conn.getresponse()
            chunks = []
            while chunk := _read_chunk(response, sock, deadline):
                chunks.append(chunk)
        except TimeoutError:
            return EXIT_TIMEOUT, None, b""
        except (OSError, http.client.HTTPException):
            return EXIT_CONNECT, None, b""
    finally:
        conn.close()
    code = EXIT_OK if 200 <= response.status < 300 else EXIT_HTTP_STATUS
    return code, response.status, b"".join(chunks)


def main(argv: list[str] | None = None) -> int:
    """Parse arguments, run the probe, print what was asked for, return the exit code."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("url")
    parser.add_argument("--connect-timeout", type=float, default=2.0, metavar="SECONDS")
    parser.add_argument("--max-time", type=float, default=4.0, metavar="SECONDS")
    parser.add_argument("--print-body", action="store_true", help="write the body to stdout")
    parser.add_argument(
        "--print-status",
        action="store_true",
        help="write the HTTP status (000 when none arrived) to stdout, like curl -w '%%{http_code}'",
    )
    args = parser.parse_args(argv)
    code, status, body = probe(args.url, args.connect_timeout, args.max_time)
    if args.print_body:
        sys.stdout.buffer.write(body)
        sys.stdout.flush()
    if args.print_status:
        print(f"{status:03d}" if status is not None else "000")
    return code


if __name__ == "__main__":
    sys.exit(main())
