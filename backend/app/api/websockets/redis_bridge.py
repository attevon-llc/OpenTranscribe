"""The Redis pub/sub bridge that carries worker events to the sockets of this process."""

import asyncio
import contextlib
import json
import logging

import redis.asyncio as redis
from redis.exceptions import RedisError
from redis.exceptions import TimeoutError as RedisTimeoutError

from app.api.websockets import connection_manager
from app.core.config import settings
from app.utils.websocket_notify import SESSION_REVOKED_EVENT

logger = logging.getLogger(__name__)

#: Event types that expose host/infrastructure detail and are never sent to non-admins,
#: even if a publisher forgets to flag them ``admin_only``.
ADMIN_ONLY_EVENT_TYPES = frozenset({"gpu_stats_update"})

# Redis client for pub/sub
redis_client: redis.Redis | None = None
_subscriber_task: asyncio.Task[None] | None = None


def setup_redis() -> None:
    """Initialize Redis connection for pub/sub notifications.

    ``redis.asyncio.from_url`` only builds a lazily-connecting pool and
    ``asyncio.create_task`` needs a running loop, not an ``await`` — so nothing here
    yields. Declaring it ``async def`` claimed otherwise (issue #320); callers must
    still invoke it from a coroutine so ``create_task`` has a loop to attach to.
    """
    global redis_client, _subscriber_task
    if not redis_client:
        # health_check_interval + keepalive keep the long-lived pub/sub connection
        # from being reaped while idle (the root cause of the subscriber silently
        # dying) and let redis-py detect a dead socket proactively.
        #
        # A connect timeout, but deliberately no socket_timeout: the subscription waits
        # in get_message(timeout=...) for as long as nothing is published, and a read
        # timeout would turn that idle wait into an error (redis-py "Timeouts" docs).
        redis_client = redis.from_url(
            settings.REDIS_URL,
            health_check_interval=30,
            socket_keepalive=True,
            socket_connect_timeout=settings.REDIS_REQUEST_CONNECT_TIMEOUT_SECONDS,
        )
        # Start Redis subscriber in background. The reference is kept: the event loop
        # holds only a weak one, so an unreferenced task can be collected mid-run
        # (asyncio.create_task docs).
        _subscriber_task = asyncio.create_task(redis_subscriber())


async def _dispatch_notification(message: dict) -> None:
    """Parse one pub/sub message and forward it to the right WebSocket client(s)."""
    if message.get("type") != "message":
        return
    try:
        notification_data = json.loads(message["data"])
    except (ValueError, TypeError, KeyError) as e:
        logger.error(f"Error decoding Redis notification: {e}", exc_info=True)
        return

    user_id = notification_data.get("user_id")
    notification_type = notification_data.get("type")

    if notification_type == SESSION_REVOKED_EVENT:
        user_uuid = notification_data.get("user_uuid")
        revoked = notification_data.get("data", {})
        epoch, jti = revoked.get("epoch"), revoked.get("jti")
        if isinstance(user_uuid, str) and isinstance(epoch, int) and not isinstance(epoch, bool):
            await connection_manager.manager.close_revoked(user_uuid, epoch)
        elif isinstance(user_uuid, str) and isinstance(jti, str) and jti:
            await connection_manager.manager.close_token(user_uuid, jti)
        else:
            logger.warning("Ignoring malformed session revocation message")
        return
    is_broadcast = notification_data.get("broadcast", False)
    data = notification_data.get("data", {})

    admin_only = bool(notification_data.get("admin_only")) or (
        notification_type in ADMIN_ONLY_EVENT_TYPES
    )

    if admin_only and notification_type:
        await connection_manager.manager.broadcast_to_admins(
            {"type": notification_type, "data": data}
        )
    elif is_broadcast and notification_type:
        await connection_manager.manager.broadcast({"type": notification_type, "data": data})
    elif user_id and notification_type:
        await connection_manager.manager.send_personal_message(
            user_id, {"type": notification_type, "data": data}
        )
    else:
        logger.warning(f"Invalid notification data: {notification_data}")


async def redis_subscriber() -> None:
    """Forward Redis pub/sub notifications to WebSocket connections.

    Wrapped in a supervised reconnect loop: a transient Redis read timeout or
    dropped connection must never permanently kill notification delivery (that
    would silently break transcription progress, downloads, etc. for the whole
    backend process). On any error we log, back off, and resubscribe. Polling
    via ``get_message`` with a short timeout means idle periods don't raise.
    """
    backoff = 1
    while True:
        try:
            assert redis_client is not None
            pubsub = redis_client.pubsub()
            await pubsub.subscribe("websocket_notifications")
            logger.info("Started Redis subscriber for WebSocket notifications")
            backoff = 1  # healthy subscription resets the backoff

            while True:
                try:
                    message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=5.0)
                except (TimeoutError, RedisTimeoutError):
                    # Idle read timeout — benign keepalive, NOT a connection loss.
                    continue
                if message is None:
                    continue
                await _dispatch_notification(message)
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                await pubsub.close()
            raise
        except (RedisError, OSError) as e:
            # Real connection loss — resubscribe with exponential backoff.
            logger.warning(f"Redis subscriber connection lost: {e}; reconnecting in {backoff}s")
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30)
        except Exception:  # subscriber-loop boundary: this task must outlive any one failure
            logger.exception(f"Unexpected Redis subscriber error; reconnecting in {backoff}s")
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30)
