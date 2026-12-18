"""Utilities for sending WebSocket notifications via Redis pub/sub.

``send_ws_event`` is the raw primitive for publishing a notification from any
synchronous code (API endpoints, Celery tasks, services): it knows nothing about
quarantine and will happily name a taken-down file to a non-admin recipient. Use it
only for events that carry no ``MediaFile`` identity (a corpus-wide counter, an
admin-migration progress tick with no file list, a DMCA §512(g) owner notice that
is deliberately exempt — see ``takedown_service``'s module docstring).

``services.notifications.file_ws_event.send_ws_event_for_file`` is **required** for anything that names a ``MediaFile``
(filename, title, thumbnail, a speaker tied to a recording, a digest/transcript
excerpt): it consults the same quarantine-suppression predicates the read
surfaces (``exclude_unavailable``/``is_unavailable``) already enforce, so a live WS
push cannot disclose what a taken-down file's 404 already hides (issue #908).

The Redis subscriber in ``app.api.websockets.redis_bridge`` picks up the published message and
forwards it to the user's active WebSocket connections.
"""

import json
import logging

from redis.exceptions import RedisError

from app.core.redis import get_request_redis

logger = logging.getLogger(__name__)


#: Not forwarded to any client: tells every API process to close the sockets a
#: revocation epoch has outdated (``api/websockets.py:ConnectionManager.close_revoked``).
SESSION_REVOKED_EVENT = "session_revoked"

#: The engine subscribes to this channel and closes the matching live sockets with 4004
#: (the v0.8.0 live transcription design notes). Payload: ``{"v": 1, "sid": <live session
#: uuid>}`` or ``{"v": 1, "sub": <user uuid>}``; the engine parses exactly these two shapes.
LIVE_CONTROL_CHANNEL = "live_control"
LIVE_CONTROL_VERSION = 1


def _publish(notification: dict, target: object, notification_type: str) -> bool:
    """Publish one message on the channel every API process subscribes to."""
    try:
        get_request_redis().publish("websocket_notifications", json.dumps(notification))
        logger.info("Published WS notification for user %s: %s", target, notification_type)
        return True
    except (RedisError, TypeError, ValueError) as e:
        logger.error(
            "Failed to publish WS notification for user %s (%s): %s",
            target,
            notification_type,
            e,
            exc_info=True,
        )
        return False


def _publish_live_control(payload: dict[str, object], target: object) -> bool:
    """Publish one revocation on :data:`LIVE_CONTROL_CHANNEL`. Best-effort, never raises."""
    try:
        get_request_redis().publish(LIVE_CONTROL_CHANNEL, json.dumps(payload))
        return True
    except (RedisError, TypeError, ValueError) as e:
        logger.error("Failed to publish live control for %s: %s", target, e, exc_info=True)
        return False


def publish_live_session_revocation(session_uuid: str) -> bool:
    """Ask every engine to close the live socket of one session (administrative end).

    Returns:
        True on success, False on failure (errors are logged, never raised).
    """
    return _publish_live_control({"v": LIVE_CONTROL_VERSION, "sid": session_uuid}, session_uuid)


def send_ws_event(user_id: int, notification_type: str, data: dict) -> bool:
    """Publish a WebSocket notification to a specific user via Redis pub/sub.

    Args:
        user_id: Internal user ID of the target recipient.
        notification_type: One of the ``NOTIFICATION_TYPE_*`` constants.
        data: Arbitrary payload dict forwarded to the frontend handler.

    Returns:
        True on success, False on failure (errors are logged, never raised).
    """
    notification = {"user_id": user_id, "type": notification_type, "data": data}
    return _publish(notification, user_id, notification_type)


def publish_session_revocation(user_uuid: str, epoch: int) -> bool:
    """Ask every API process to close *user_uuid*'s sockets opened by ``epoch``.

    Best-effort, like every publish here. When it fails, a socket already open stays
    open until it reconnects, and that handshake is refused by the epoch check; nothing
    the epoch revoked is accepted again.

    Returns:
        True on success, False on failure (errors are logged, never raised).
    """
    notification = {"type": SESSION_REVOKED_EVENT, "user_uuid": user_uuid, "data": {"epoch": epoch}}
    published = _publish(notification, user_uuid, SESSION_REVOKED_EVENT)
    # A user-wide revocation also ends that user's live sockets, which carry a live token and
    # no access-token epoch.
    live = _publish_live_control({"v": LIVE_CONTROL_VERSION, "sub": user_uuid}, user_uuid)
    return published and live


def publish_token_revocation(user_uuid: str, jti: str) -> bool:
    """Ask every API process to close *user_uuid*'s sockets opened with access token ``jti``.

    Sent by a single-session logout, which blacklists that one token rather than stamping
    a user-wide epoch. Best-effort like every publish here: a socket that misses it is
    still closed when its token expires.

    Returns:
        True on success, False on failure (errors are logged, never raised).
    """
    notification = {"type": SESSION_REVOKED_EVENT, "user_uuid": user_uuid, "data": {"jti": jti}}
    published = _publish(notification, user_uuid, SESSION_REVOKED_EVENT)
    # Live tokens are not tied to the access token's jti, so a single-session logout ends the
    # user's live sockets too.
    live = _publish_live_control({"v": LIVE_CONTROL_VERSION, "sub": user_uuid}, user_uuid)
    return published and live
