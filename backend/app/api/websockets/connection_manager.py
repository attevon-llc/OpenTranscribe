"""The in-process registry of open sockets and the bounded fan-out that feeds them."""

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from fastapi import WebSocket
from fastapi import WebSocketDisconnect

from app.core.config import settings

logger = logging.getLogger(__name__)


#: Sent when an open socket is closed because its user's sessions were revoked, or because
#: the access token that authenticated it expired. The SPA re-checks the session over HTTP
#: (refreshing it when it can) before reconnecting rather than retrying blindly.
SESSION_REVOKED_CLOSE = 4004


@dataclass(frozen=True)
class SocketAuth:
    """Who authenticated a socket, and with which access token.

    ``jti`` / ``issued_at`` / ``expires_at`` come from a local access token's claims and
    are ``None`` for a socket an external verifier authenticated.
    """

    user_uuid: str | None
    authenticated_at: int
    jti: str | None = None
    issued_at: int | None = None
    expires_at: int | None = None

    def predates(self, epoch: int) -> bool:
        """Whether a revocation epoch outdates this socket.

        Compares the token's own ``iat`` with the epoch, as the HTTP verdict does
        (``TokenService._issued_before_user_epoch``), so the answer does not depend on this
        host's clock agreeing with the host that stamped the epoch. ``<=`` rather than the
        verdict's ``<``: a token minted in the epoch's own second is closed too, which costs
        one reconnect that its handshake then accepts. Without an ``iat``, falls back to
        when this process accepted the socket.
        """
        if self.issued_at is not None:
            return self.issued_at <= epoch
        return self.authenticated_at <= epoch


def _socket_auth(user_uuid: str | None, claims: dict[str, Any] | None) -> SocketAuth:
    """Build the :class:`SocketAuth` record for a freshly authenticated socket."""

    def _int(name: str) -> int | None:
        value = (claims or {}).get(name)
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    jti = (claims or {}).get("jti")
    return SocketAuth(
        user_uuid=user_uuid,
        authenticated_at=int(time.time()),
        jti=jti if isinstance(jti, str) else None,
        issued_at=_int("iat"),
        expires_at=_int("exp"),
    )


#: Upper bound on one fan-out send. A client that cannot take a frame in this long is
#: dropped and closed (it reconnects), instead of delaying everyone else's notifications.
WS_SEND_TIMEOUT_S = 5.0


@dataclass
class _Outbox:
    """One socket's bounded queue of frames and the task that writes them, in order."""

    queue: asyncio.Queue[str]
    writer: asyncio.Task[None] | None = None


def _new_send_queue() -> asyncio.Queue[str]:
    return asyncio.Queue(maxsize=max(1, settings.WS_SEND_QUEUE_SIZE))


async def _close_quietly(websocket: WebSocket) -> None:
    """Close a stalled socket without waiting on it: the close frame can stall too."""
    with contextlib.suppress(Exception):
        async with asyncio.timeout(WS_SEND_TIMEOUT_S):
            await websocket.close(code=1013, reason="Client too slow")


class ConnectionManager:
    """Open sockets by user, with a bounded per-socket send queue for the fan-out."""

    def __init__(self) -> None:
        """Start with no sockets."""
        # user_id -> List[WebSocket]
        self.active_connections: dict[int, list[WebSocket]] = {}
        # Sockets whose user held an admin tier when the connection was opened.
        self.admin_connections: set[WebSocket] = set()
        # socket -> who authenticated it and with which token, for the revocation closes.
        self.socket_owners: dict[WebSocket, SocketAuth] = {}
        # socket -> its bounded send queue and writer task (see _fan_out).
        self.outboxes: dict[WebSocket, _Outbox] = {}
        # Close tasks for dropped sockets; referenced so they are not garbage collected.
        self._closers: set[asyncio.Task[None]] = set()

    def open_sockets(self, user_id: int | None = None) -> int:
        """Sockets open in this process, or for ``user_id`` only."""
        if user_id is not None:
            return len(self.active_connections.get(user_id, []))
        return len(self.socket_owners)

    def connect(
        self,
        websocket: WebSocket,
        user_id: int,
        host_telemetry: bool = False,
        user_uuid: str | None = None,
        claims: dict[str, Any] | None = None,
    ) -> None:
        """Register a WebSocket connection for a user (accept() must be called before this).

        Bookkeeping only — no I/O — so it is a plain function, mirroring ``disconnect``.
        It is still owned by the connection's own coroutine; nothing outside this
        process may touch ``manager`` (publish via ``utils/websocket_notify.py``).
        """
        if user_id not in self.active_connections:
            self.active_connections[user_id] = []
        self.active_connections[user_id].append(websocket)
        if host_telemetry:
            self.admin_connections.add(websocket)
        self.socket_owners[websocket] = _socket_auth(user_uuid, claims)
        self.outboxes[websocket] = _Outbox(_new_send_queue())
        logger.info(f"User {user_id} connected. Total connections: {len(self.active_connections)}")

    async def drain(self, code: int = 1001) -> int:
        """Close every open socket so shutdown does not hang to SIGKILL.

        Nothing closed WebSockets on shutdown (issue #284 A1.21): the lifespan cancelled
        its background tasks but left sockets open, so the process waited on them until
        the orchestrator's grace period expired and SIGKILLed it — dropping every stream
        mid-message instead of letting clients reconnect cleanly.

        1001 ("going away") is the correct code here: it tells the client this endpoint
        is shutting down normally, which the frontend's reconnect logic treats as a
        retry rather than an error.

        Args:
            code: WebSocket close code to send.

        Returns:
            Number of sockets closed.
        """
        import contextlib

        sockets = [ws for conns in self.active_connections.values() for ws in conns]
        for box in self.outboxes.values():
            self._retire(box)
        self.outboxes.clear()
        for ws in sockets:
            # A socket already torn down by the peer raises here; that is a successful
            # drain, not a failure.
            with contextlib.suppress(Exception):
                await ws.close(code=code)
        self.active_connections.clear()
        self.admin_connections.clear()
        self.socket_owners.clear()
        if sockets:
            logger.info("Drained %d WebSocket connection(s) on shutdown", len(sockets))
        return len(sockets)

    async def close_revoked(self, user_uuid: str, epoch: int) -> int:
        """Close *user_uuid*'s sockets whose token the revocation ``epoch`` outdates.

        See :meth:`SocketAuth.predates`. Sockets whose token is newer than the epoch
        passed the epoch check at their handshake and are left alone. Bookkeeping is
        removed by each connection's own coroutine when its receive loop sees the close.

        Returns:
            Number of sockets closed.
        """
        return await self._close_where(
            lambda auth: auth.user_uuid == user_uuid and auth.predates(epoch)
        )

    async def close_token(self, user_uuid: str, jti: str) -> int:
        """Close *user_uuid*'s sockets authenticated with the access token ``jti``.

        Used when one session logs out: its access token is blacklisted, so a socket it
        opened must not outlive it. A socket the same session opened with an earlier
        access token is bounded by that token's expiry instead (``websocket_endpoint``).

        Returns:
            Number of sockets closed.
        """
        return await self._close_where(lambda auth: auth.user_uuid == user_uuid and auth.jti == jti)

    async def _close_where(self, doomed_if: Any) -> int:
        doomed = [ws for ws, auth in self.socket_owners.items() if doomed_if(auth)]
        for ws in doomed:
            with contextlib.suppress(Exception):
                await ws.close(code=SESSION_REVOKED_CLOSE, reason="Session revoked")
        if doomed:
            logger.info("Closed %d WebSocket(s) after a session revocation", len(doomed))
        return len(doomed)

    def disconnect(self, websocket: WebSocket, user_id: int) -> None:
        """Forget a socket and discard its unsent frames."""
        # Tolerates a socket the fan-out already dropped for stalling: its own coroutine
        # still runs this when its receive loop ends.
        self.admin_connections.discard(websocket)
        self.socket_owners.pop(websocket, None)
        box = self.outboxes.pop(websocket, None)
        if box is not None:
            self._retire(box)
        sockets = self.active_connections.get(user_id)
        if sockets is not None and websocket in sockets:
            sockets.remove(websocket)
            if not sockets:
                del self.active_connections[user_id]
            logger.info(
                f"User {user_id} disconnected. Total connections: {len(self.active_connections)}"
            )

    async def send_personal_message(self, user_id: int, message: dict[str, Any]) -> None:
        """Queue ``message`` for every socket of ``user_id``."""
        # A copy: each send yields to the loop, and a tab that connects or closes
        # meanwhile mutates the live list (removing one skipped the next tab).
        targets = [(ws, user_id) for ws in self.active_connections.get(user_id, [])]
        await self._fan_out(targets, json.dumps(message))

    async def broadcast(self, message: dict[str, Any]) -> None:
        """Queue ``message`` for every open socket."""
        # A snapshot, for the same reason: a connect or disconnect during the fan-out
        # raised "dictionary changed size during iteration", which the subscriber took
        # for a lost connection, dropping every notification published while it resubscribed.
        targets = [
            (ws, user_id)
            for user_id, sockets in list(self.active_connections.items())
            for ws in list(sockets)
        ]
        await self._fan_out(targets, json.dumps(message))

    async def broadcast_to_admins(self, message: dict[str, Any]) -> None:
        """Send to administrator sockets only (e.g. host GPU telemetry)."""
        targets = [(ws, self._owner_id(ws)) for ws in list(self.admin_connections)]
        await self._fan_out(targets, json.dumps(message))

    def _owner_id(self, websocket: WebSocket) -> int | None:
        for user_id, sockets in self.active_connections.items():
            if websocket in sockets:
                return user_id
        return None

    async def _fan_out(self, targets: Sequence[tuple[WebSocket, int | None]], payload: str) -> None:
        """Queue ``payload`` for every target and return without waiting for any send.

        One subscriber task delivers every notification for the process. Awaiting the sends
        (even concurrently, each bounded by ``WS_SEND_TIMEOUT_S``) held that task for as
        long as the slowest client took, so one stalled tab delayed every later
        notification for everyone and let Redis's pub/sub output buffer fill (concurrency
        audit M7). Each socket now has a bounded queue (``WS_SEND_QUEUE_SIZE``) drained in
        order by its own writer task, so the subscriber only enqueues. A socket whose queue
        is full, or whose send exceeds ``WS_SEND_TIMEOUT_S``, is dropped and closed; the
        client reconnects. A socket that left after the snapshot was taken is skipped.
        """
        for websocket, user_id in targets:
            box = self.outboxes.get(websocket)
            if box is None or websocket not in self.socket_owners:
                continue
            if box.writer is None or box.writer.done():
                # A writer only ends when its socket is dropped (and the box removed) or
                # its event loop stopped; start a fresh queue on the running loop with it.
                box.queue = _new_send_queue()
                box.writer = asyncio.create_task(self._write(websocket, user_id, box))
            try:
                box.queue.put_nowait(payload)
            except asyncio.QueueFull:
                self._drop(websocket, user_id, "its send queue is full")

    async def _write(self, websocket: WebSocket, user_id: int | None, box: _Outbox) -> None:
        """Send one socket's queued frames in order until it is dropped or disconnects."""
        while True:
            payload = await box.queue.get()
            try:
                async with asyncio.timeout(WS_SEND_TIMEOUT_S):
                    await websocket.send_text(payload)
            except TimeoutError:
                self._drop(websocket, user_id, f"a send took longer than {WS_SEND_TIMEOUT_S} s")
                return
            except (WebSocketDisconnect, RuntimeError, OSError):
                # A failed send ends the socket; keeping the writer would repeat it for every frame.
                logger.error(f"Error sending WebSocket message to user {user_id}", exc_info=True)
                self._drop(websocket, user_id, "a send failed")
                return
            finally:
                box.queue.task_done()

    def _drop(self, websocket: WebSocket, user_id: int | None, why: str) -> None:
        logger.warning("Dropping a WebSocket of user %s: %s", user_id, why)
        self._forget(websocket, user_id)
        closer = asyncio.create_task(_close_quietly(websocket))
        self._closers.add(closer)
        closer.add_done_callback(self._closers.discard)

    @staticmethod
    def _retire(box: _Outbox) -> None:
        """Discard a removed socket's unsent frames and stop its writer."""
        while not box.queue.empty():
            box.queue.get_nowait()
            box.queue.task_done()
        if box.writer is not None and box.writer is not asyncio.current_task():
            box.writer.cancel()

    async def flush(self) -> None:
        """Wait until every queued frame is sent or its socket dropped, and drops closed."""
        async with asyncio.TaskGroup() as group:
            for box in list(self.outboxes.values()):
                group.create_task(box.queue.join())
        if self._closers:
            await asyncio.wait(set(self._closers))

    def _forget(self, websocket: WebSocket, user_id: int | None) -> None:
        if user_id is None:
            user_id = self._owner_id(websocket)
        if user_id is not None:
            self.disconnect(websocket, user_id)
        else:
            self.admin_connections.discard(websocket)
            self.socket_owners.pop(websocket, None)


manager = ConnectionManager()
