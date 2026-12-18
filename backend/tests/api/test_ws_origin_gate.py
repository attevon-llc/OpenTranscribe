"""The ``/api/ws`` handshake must refuse a cross-origin ``Origin`` (issue #903).

The WebSocket handshake is **not** subject to the same-origin policy and browsers
attach cookies to it, while this app's CORS and CSRF middleware are both
``BaseHTTPMiddleware``-based and do not run on the WebSocket path. So before this
gate, any page on any origin could open a socket in a visiting authenticated
user's browser, the ``access_token`` cookie went along, ``_try_authenticate_token``
succeeded, and the attacker's page received that user's live event stream —
transcription progress, file events, notifications — for as long as it held the
socket open. Zero prior access required.

These drive the REAL route through Starlette's ASGI ``TestClient``. Two notes
that cost time when this was written:

* **The path is ``/api/ws``, not ``/ws``.** ``websockets.router`` declares
  ``/ws`` and ``main.py`` mounts ``api_router`` under ``settings.API_PREFIX``.
  A websocket to an unmatched path is closed by Starlette's router with a clean
  **1000**, which looks exactly like the app deciding to hang up — that is the
  "unexplained clean disconnect" ``test_handler_and_ws_hardening.py`` records.
* **Refusal happens BEFORE ``accept()``**, so ``websocket_connect(...)`` raises on
  ENTRY. A test that got as far as the ``with`` body would be proving the
  opposite of what it claims: an accepted socket is a server-side connection the
  attacker's page already holds.

⚠️ ``WebSocketRoute`` has no ``.methods`` attribute, so a route-table test that
filters on it selects nothing and passes vacuously. These are functional.
"""

from __future__ import annotations

import json

import pytest
from starlette.websockets import WebSocketDisconnect

# Reaching this close code means the handshake got past the Origin gate and into
# the authentication step — i.e. the gate allowed the connection.
_PAST_THE_GATE = (4003, "Invalid token")


def _connect_and_read_first_frame(client, **kwargs) -> dict[str, object]:
    """Open ``/api/ws``, offer a bogus token, and return the first frame back.

    Only reachable when the handshake was accepted; a refused handshake raises out
    of ``websocket_connect`` before this can run.
    """
    with client.websocket_connect("/api/ws", **kwargs) as websocket:
        websocket.send_text(json.dumps({"type": "authenticate", "token": "bogus"}))
        # TestClient.receive() is untyped; naming the ASGI message shape it returns
        # keeps every use below checked instead of widening to Any.
        frame: dict[str, object] = websocket.receive()
        return frame


def test_a_cross_origin_handshake_is_refused_before_accept(client):
    """The control this issue is about: a foreign origin never gets a socket.

    Watched red first — the pre-fix handler accepted the handshake from
    ``https://evil.example`` and went straight on to authenticate it.
    """
    with pytest.raises(WebSocketDisconnect) as excinfo:
        with client.websocket_connect("/api/ws", headers={"Origin": "https://evil.example"}):
            pytest.fail("the handshake was accepted from a foreign origin")

    assert excinfo.value.code == 4403, excinfo.value.reason


def test_an_origin_that_merely_prefixes_an_allowed_one_is_refused(client):
    """``https://localhost:5173.evil.example`` is not ``http://localhost:5173``.

    Guards against a substring/``startswith`` comparison — the classic way an
    origin allowlist ends up allowing an attacker-controlled subdomain.
    """
    with pytest.raises(WebSocketDisconnect) as excinfo:
        with client.websocket_connect(
            "/api/ws", headers={"Origin": "http://localhost:5173.evil.example"}
        ):
            pytest.fail("a look-alike origin was accepted")

    assert excinfo.value.code == 4403, excinfo.value.reason


def test_an_allowlisted_origin_still_connects(client):
    """Control: an origin in ``settings.CORS_ORIGINS`` reaches authentication.

    Without this, the two tests above would also pass if the gate refused
    everything.
    """
    frame = _connect_and_read_first_frame(client, headers={"Origin": "http://localhost:5173"})

    assert (frame["code"], frame["reason"]) == _PAST_THE_GATE, frame


def test_a_same_origin_handshake_still_connects(client):
    """Control, and the reason the gate is not keyed on ``CORS_ORIGINS`` alone.

    ``CORS_ORIGINS`` is set by no shipped compose file — it defaults to the two
    Vite dev URLs — because a same-origin SPA behind nginx never needs CORS. A
    gate that consulted only the allowlist would therefore refuse the WebSocket in
    every real deployment. ``testserver`` is the TestClient's own host, and is
    deliberately NOT in ``CORS_ORIGINS``.
    """
    from app.core.config import settings

    assert "http://testserver" not in settings.CORS_ORIGINS, (
        "this test proves the same-origin branch; it is meaningless if the host is also allowlisted"
    )

    frame = _connect_and_read_first_frame(client, headers={"Origin": "http://testserver"})

    assert (frame["code"], frame["reason"]) == _PAST_THE_GATE, frame


def test_the_same_origin_branch_works_behind_a_tls_proxy_on_a_nonstandard_port(client):
    """The shape a REAL deployment produces — which the ``testserver`` control above
    does not, and that gap is why the gate shipped refusing production traffic.

    ``testserver`` has no port and no ``X-Forwarded-Proto``, so the control passes
    without ever exercising either half of ``_request_origin``. Every shipped mode
    puts the browser on a port (``FRONTEND_PORT=5173``, ``PKI_HTTPS_PORT=5182``) and
    terminates TLS at nginx, so the pair below — and not the control — is what has to
    work. It only does when nginx forwards ``Host $http_host`` (port intact) and
    ``X-Forwarded-Proto $scheme``; see ``unit/tooling/test_nginx_websocket_origin_headers.py``,
    which pins that on the nginx side.
    """
    frame = _connect_and_read_first_frame(
        client,
        headers={
            "Host": "box.example:5182",
            "X-Forwarded-Proto": "https",
            "Origin": "https://box.example:5182",
        },
    )

    assert (frame["code"], frame["reason"]) == _PAST_THE_GATE, frame


def test_a_port_stripped_host_no_longer_matches_the_browsers_origin(client):
    """Characterisation, and deliberately asserting the REFUSAL.

    This is the exact traffic ``proxy_set_header Host $host`` produced: nginx drops
    the ``:port``, so the backend reconstructs ``https://box.example`` and compares it
    to a browser ``Origin`` of ``https://box.example:5182``. The gate is right to
    refuse — a different port IS a different origin — so the defect was in the proxy
    config, not here.

    Kept as a test so the tempting "fix" is blocked: loosening the comparison to
    ignore ports would make this pass, and would admit any other service sharing the
    host, which is precisely the cross-origin socket #903 exists to refuse.
    """
    with pytest.raises(WebSocketDisconnect) as excinfo:
        with client.websocket_connect(
            "/api/ws",
            headers={
                "Host": "box.example",
                "X-Forwarded-Proto": "https",
                "Origin": "https://box.example:5182",
            },
        ):
            pytest.fail("a port-stripped Host was treated as same-origin")

    assert excinfo.value.code == 4403, excinfo.value.reason


_LAN_ORIGIN = "http://10.10.10.20:5173"


def test_a_lan_address_origin_connects_when_the_proxy_forwards_its_host(client):
    """An app opened at a LAN or server IP needs no CORS_ORIGINS entry.

    This is the traffic nginx (``Host $http_host``) and the Vite dev proxy
    (``changeOrigin: false``) produce for a browser at ``http://10.10.10.20:5173``.
    """
    from app.core.config import settings

    assert _LAN_ORIGIN not in settings.CORS_ORIGINS, (
        "this test proves the same-origin branch; it is meaningless if the LAN origin is allowlisted"
    )

    frame = _connect_and_read_first_frame(
        client, headers={"Host": "10.10.10.20:5173", "Origin": _LAN_ORIGIN}
    )

    assert (frame["code"], frame["reason"]) == _PAST_THE_GATE, frame


def test_a_foreign_origin_is_refused_on_a_lan_address(client):
    """Control for the test above: the LAN Host admits only its own origin."""
    with pytest.raises(WebSocketDisconnect) as excinfo:
        with client.websocket_connect(
            "/api/ws", headers={"Host": "10.10.10.20:5173", "Origin": "http://evil.example"}
        ):
            pytest.fail("a foreign origin was accepted on a LAN Host")

    assert excinfo.value.code == 4403, excinfo.value.reason


def test_a_lan_origin_behind_a_host_rewriting_proxy_is_refused(client):
    """Characterisation of the dev-proxy defect, asserting the REFUSAL.

    With ``changeOrigin: true`` the Vite proxy sent ``Host: backend:8080``, so a
    browser at the LAN address looked cross-site. The gate is right to refuse that;
    the fix belongs in the proxy (``unit/tooling/test_nginx_websocket_origin_headers.py``).
    """
    with pytest.raises(WebSocketDisconnect) as excinfo:
        with client.websocket_connect(
            "/api/ws", headers={"Host": "backend:8080", "Origin": _LAN_ORIGIN}
        ):
            pytest.fail("an origin that does not match the forwarded Host was accepted")

    assert excinfo.value.code == 4403, excinfo.value.reason


def test_a_handshake_with_no_origin_header_still_connects(client):
    """Control: non-browser clients are unaffected.

    curl, a cron script and an agent send no ``Origin`` — and carry no ambient
    cookie for another site to abuse, which is the whole threat here. This app's
    non-UI API is a deliberate feature, so refusing them would be a regression,
    not extra safety.
    """
    frame = _connect_and_read_first_frame(client)

    assert (frame["code"], frame["reason"]) == _PAST_THE_GATE, frame
