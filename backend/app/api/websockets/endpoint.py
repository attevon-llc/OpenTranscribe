"""The ``/ws`` route: admission, handshake, then the keep-alive loop of one socket."""

import asyncio
import contextlib
import json
import logging
import time

from fastapi import APIRouter
from fastapi import WebSocket
from fastapi import WebSocketDisconnect

from app.api.websockets import connection_manager
from app.api.websockets import handshake
from app.api.websockets import redis_bridge
from app.services.notifications import ws_admission
from app.utils.client_ip import resolve_client_ip

logger = logging.getLogger(__name__)

router = APIRouter()


async def _receive_until(websocket: WebSocket, expires_at: int | None) -> str | None:
    """Next client frame, or ``None`` once the token that opened the socket has expired.

    A socket must not outlive its access token: revocation reaches an open socket only
    through a best-effort broadcast, so the expiry is what bounds a socket that missed one
    (a single-session logout of an earlier token, a replica that missed an outage-time
    revocation). The SPA treats the 4004 close as "re-check the session" and reconnects
    with its refreshed token.
    """
    if expires_at is None:
        return await websocket.receive_text()
    remaining = expires_at - time.time()
    if remaining > 0:
        try:
            return await asyncio.wait_for(websocket.receive_text(), timeout=remaining)
        except TimeoutError:
            pass
    with contextlib.suppress(Exception):
        await websocket.close(
            code=connection_manager.SESSION_REVOKED_CLOSE, reason="Session expired"
        )
    return None


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    """WebSocket endpoint with first-message authentication.

    Authentication flow:
    0. Reject the handshake outright if ``Origin`` is not allowed
       (:func:`handshake.origin_is_allowed`) — before ``accept()``, so a foreign page never
       holds a server-side connection object at all.
    1. Accept the raw WebSocket connection.
    2. Try cookie-based auth (``access_token`` cookie).
    3. If no cookie, wait up to 10 s for a first-message ``authenticate`` frame.
    4. On success, register the connection and proceed with the normal
       message loop; on failure, close with an appropriate error code.

    Deliberately does NOT take ``db: Session = Depends(get_db)``: a WebSocket route's
    injected dependencies stay open for the *whole connection*, not just one
    request/response like HTTP — and this connection can live for hours. DB access is
    only needed for the few-millisecond auth check below, so each attempt opens its own
    short-lived ``session_scope()`` instead. Holding a session open for the connection's
    full lifetime left an idle, uncommitted transaction checked out of the pool for as
    long as the socket stayed connected: wasted a pool slot, silently discarded any
    write from the external-auth user-sync path (``get_db``'s cleanup only closes, which
    rolls back — it never commits), and could block a schema migration waiting on the
    same table for as long as any client stayed connected.
    """
    # Origin gate FIRST — before redis_bridge.setup_redis(), before accept(). Closing a
    # WebSocket that was never accepted rejects the handshake itself, so an
    # unauthorized peer never reaches a message loop and never costs a connection.
    # Note the two faces of that refusal: on the wire uvicorn turns a pre-accept
    # close into an **HTTP 403** on the handshake (verified against a real
    # uvicorn), because there is no WebSocket yet to carry a close code; the 4403
    # travels in the ASGI message and is what an ASGI-level client (Starlette's
    # TestClient) observes. Both mean the same thing: no socket was opened.
    if not handshake.origin_is_allowed(websocket):
        logger.warning(
            "Rejected WebSocket handshake from disallowed origin %r (host=%r)",
            websocket.headers.get("origin"),
            websocket.headers.get("host"),
        )
        await websocket.close(code=4403, reason="Origin not allowed")
        return

    # Initialize Redis subscriber if not already running
    redis_bridge.setup_redis()

    # Admission limits, still before accept(): a refused handshake never holds a socket.
    if not ws_admission.process_has_room(connection_manager.manager.open_sockets()):
        logger.warning("Refused a WebSocket handshake: this process is at its socket limit")
        await websocket.close(code=ws_admission.TRY_AGAIN_LATER_CLOSE, reason="Server busy")
        return
    if not await ws_admission.handshake_allowed(
        redis_bridge.redis_client, resolve_client_ip(websocket)
    ):
        logger.warning("Refused a WebSocket handshake: per-IP handshake rate limit reached")
        await websocket.close(
            code=ws_admission.TRY_AGAIN_LATER_CLOSE, reason="Too many connections"
        )
        return

    # Accept the connection, then authenticate
    await websocket.accept()

    authenticated = await handshake.authenticate_handshake(websocket)
    if authenticated is None:
        return
    user, auth_token = authenticated

    if not ws_admission.user_has_room(connection_manager.manager.open_sockets(user.id)):
        logger.warning("Refused a WebSocket for user %s: per-user socket limit reached", user.id)
        await websocket.close(
            code=ws_admission.TRY_AGAIN_LATER_CLOSE, reason="Too many connections"
        )
        return

    # Register the authenticated connection
    connection_manager.manager.connect(
        websocket,
        user.id,
        host_telemetry=handshake.may_receive_host_telemetry(user),
        user_uuid=str(user.uuid),
        claims=handshake.local_claims(auth_token) if auth_token else None,
    )
    # Send initial connection status
    await websocket.send_text(
        json.dumps(
            {
                "type": "connection_established",
                "message": "Connected to WebSocket server",
            }
        )
    )

    await _serve_authenticated(websocket, user.id)


async def _serve_authenticated(websocket: WebSocket, user_id: int) -> None:
    """Message loop of a registered socket, until the peer leaves or its token expires."""
    owner = connection_manager.manager.socket_owners.get(websocket)
    expires_at = owner.expires_at if owner else None
    try:
        while True:
            # Wait for messages (keep the connection alive)
            data = await _receive_until(websocket, expires_at)
            if data is None:
                connection_manager.manager.disconnect(websocket, user_id)
                return
            # Silently drop auth messages that arrive in the echo loop
            # (e.g. from cookie-auth clients that also send first-message auth)
            try:
                msg = json.loads(data)
                if isinstance(msg, dict) and msg.get("type") == "authenticate":
                    continue
            except (json.JSONDecodeError, TypeError):
                pass
            # Echo back for debugging/heartbeat
            await websocket.send_text(json.dumps({"type": "echo", "data": data}))
    except WebSocketDisconnect:
        connection_manager.manager.disconnect(websocket, user_id)
    except Exception:  # per-connection boundary: one socket's failure must not reach the others
        logger.exception("WebSocket error")
        connection_manager.manager.disconnect(websocket, user_id)
