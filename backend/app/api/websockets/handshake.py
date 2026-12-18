"""Handshake authentication and the origin policy of the ``/ws`` route."""

import asyncio
import contextlib
import json
import logging
from typing import Any

from fastapi import WebSocket
from fastapi import WebSocketDisconnect
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.endpoints.auth.lifecycle_gates import admitted_on_optional_auth
from app.auth.roles import ELEVATED_ROLES
from app.auth.service_token_format import looks_like_service_token
from app.auth.token_service import token_service
from app.auth.token_verify import verify_token
from app.core.auth_types import AUTH_TYPE_SERVICE
from app.core.capabilities import capability_enabled
from app.core.config import settings
from app.core.db_overload import OVERLOAD_EXCEPTION_CLASSES
from app.core.db_overload import overload_cause
from app.core.db_overload import reraise_db_overload
from app.core.exceptions import AuthenticationError
from app.db.session_utils import session_scope
from app.models.user import User
from app.services.accounts.user_queries import get_user_by_uuid
from app.services.notifications import ws_admission

logger = logging.getLogger(__name__)


def _try_authenticate_token(token: str, db: Session, websocket: WebSocket) -> User | None:
    """Validate a token (local JWT or external provider) and return the User, or None.

    Cloud-edition seam: an external session token authenticates the socket via the
    registered external verifier before the local-JWT path, mirroring
    ``get_current_user``. The community edition registers no verifier, so the
    external branch is skipped and behavior is identical (local JWT only). On any
    failure (no match, invalid token, or an account any lifecycle gate refuses, as on
    optional-auth routes) the caller closes with 4003.

    A service token (issue #1393) never opens the notification socket: it is refused
    (4003) before the external seam, so it is never offered to a verifier either.
    """
    if looks_like_service_token(token):
        return None
    # Cloud-edition seam: offer the token to registered external verifiers first.
    try:
        from app.auth.provider_registry import has_verifiers

        if has_verifiers():
            from app.auth.external_session import external_session_expired
            from app.auth.external_sync import sync_external_user_to_db
            from app.auth.provider_registry import verify_external_token

            # TokenVerifier takes an HTTPConnection, the shared base of Request and
            # WebSocket, so the handshake's headers/cookies reach the verifier.
            external_identity = verify_external_token(token, websocket)
            if external_identity is not None:
                if external_session_expired(external_identity):
                    return None
                external_user = sync_external_user_to_db(db, external_identity)
                if not external_user.is_active or not admitted_on_optional_auth(
                    external_user, websocket, db
                ):
                    return None
                return external_user
    except SQLAlchemyError as e:
        reraise_db_overload(e)
        # Never let an external-auth problem break local WS authentication;
        # fall through to the local-JWT path.
        logger.warning(f"WebSocket external token authentication error: {e}", exc_info=True)

    try:
        payload = verify_token(token)
        user_identifier = payload.get("sub")  # UUID string
        if not user_identifier:
            return None

        # Same revocation verdict as the HTTP dependencies — one function, not a copy:
        # a copy here once dropped `iat`, so logout-all never reached the handshake.
        if token_service.access_token_revoked(payload, db):
            logger.warning(
                "Rejected revoked token on WebSocket (jti=%s...)", str(payload.get("jti"))[:8]
            )
            return None

        user = get_user_by_uuid(db, user_identifier)
        if user is None or not user.is_active or user.auth_type == AUTH_TYPE_SERVICE:
            return None
        if not admitted_on_optional_auth(user, websocket, db):
            return None
        return user
    except (AuthenticationError, SQLAlchemyError) as e:
        reraise_db_overload(e)
        logger.error(f"WebSocket token authentication error: {e!s}", exc_info=True)
        return None


def local_claims(token: str) -> dict[str, Any] | None:
    """The claims of a local access token that just authenticated a socket, else ``None``.

    ``None`` for a token an external verifier accepted: it carries no local ``jti``/``exp``
    and its lifetime is that verifier's business.
    """
    try:
        claims: dict[str, Any] = verify_token(token)
    except AuthenticationError:
        # An external verifier accepted this socket, so there is no local claim set to bound it.
        logger.debug("Socket token is not a local access token", exc_info=True)
        return None
    return claims


def _normalize_origin(origin: str) -> str:
    """Lower-case an origin and drop a trailing slash, for exact comparison."""
    return origin.strip().rstrip("/").lower()


def _request_origin(websocket: WebSocket) -> str | None:
    """The origin the handshake was addressed TO, for a same-origin comparison.

    Reconstructed from ``Host`` plus the forwarded scheme, which is what nginx
    supplies for ``/api/ws`` (``proxy_set_header Host $http_host`` +
    ``X-Forwarded-Proto $scheme``). Falls back to the connection's own scheme,
    mapping the WebSocket schemes onto the HTTP ones an ``Origin`` header uses.
    """
    host = websocket.headers.get("host")
    if not host:
        return None
    forwarded = websocket.headers.get("x-forwarded-proto")
    if forwarded:
        # A chain of proxies appends, so the client-facing scheme is the first.
        scheme = forwarded.split(",")[0].strip()
    else:
        scheme = {"ws": "http", "wss": "https"}.get(websocket.url.scheme, websocket.url.scheme)
    return _normalize_origin(f"{scheme}://{host}")


def may_receive_host_telemetry(user: Any) -> bool:
    """Whether this user's socket may receive host/infrastructure events (``gpu_stats_update``).

    Mirrors ``GET /api/system/stats``, which is gated by the ``system.hardware_stats``
    capability: on a deployment where that capability is hidden from tenants (platform-audience
    capability, hidden for organization users) only platform staff (``is_superuser``) pass, so a
    tenant's own admin never sees another tenant's or the host's telemetry. Where the capability
    is on (community edition) an admin or super admin passes.
    """
    if bool(getattr(user, "is_superuser", False)):
        return True
    return user.role in ELEVATED_ROLES and capability_enabled("system.hardware_stats")


def origin_is_allowed(websocket: WebSocket) -> bool:
    """Whether this handshake's ``Origin`` may open a socket (issue #903).

    The WebSocket handshake is **not** subject to the same-origin policy and
    browsers attach cookies to it, while this app's CORS and CSRF middleware are
    both ``BaseHTTPMiddleware``-based and do not run on the WebSocket path. So
    without this check, a page on any origin could open a socket in a visiting
    authenticated user's browser, the ``access_token`` cookie would go along, and
    that page would receive the user's live event stream — cross-site WebSocket
    hijacking, needing no prior access.

    Three cases pass:

    * **No ``Origin`` header** — a non-browser client (curl, a cron job, an
      agent). This app's non-UI API is a deliberate feature, and such a client
      carries no ambient cookie for another site to abuse, so refusing it would
      cost real functionality and buy nothing.
    * **Same origin as the request itself.** ``CORS_ORIGINS`` is set by no shipped
      compose file — it defaults to the two Vite dev URLs — because a same-origin
      SPA behind nginx never needs CORS. Keying only off the allowlist would
      therefore refuse the WebSocket in every production deployment.
    * **An origin in ``settings.CORS_ORIGINS``** — the same list ``main.py`` hands
      ``CORSMiddleware``, deliberately reused rather than duplicated, since a
      second allowlist would drift from the first.

    Comparison is exact (after case/trailing-slash normalisation), never a prefix
    test: ``http://localhost:5173.evil.example`` starts with an allowed origin.
    """
    origin = websocket.headers.get("origin")
    if not origin:
        return True

    allowed = {_normalize_origin(o) for o in settings.CORS_ORIGINS if o}
    if "*" in allowed:
        # Parity with CORSMiddleware. main.py already refuses to boot with a
        # wildcard in a hardened environment, so this only reaches a dev stack.
        return True

    normalized = _normalize_origin(origin)
    return normalized in allowed or normalized == _request_origin(websocket)


def _authenticate_in_session(token: str, websocket: WebSocket) -> User | None:
    """Verify ``token`` in a short-lived session; return the user detached, or None.

    Synchronous on purpose and always called through ``run_in_threadpool``: the pool
    checkout (which waits up to the pool timeout when the pool is busy), the user query and
    the token verification would otherwise run on the event loop that every other request
    and socket in the process shares, and a reconnect storm would stall all of them.
    """
    with session_scope() as db:
        user = _try_authenticate_token(token, db, websocket)
        # session_scope() commits on exit, which expires every attribute on `user`
        # (SQLAlchemy's default expire_on_commit); the caller reads loaded columns after
        # the session is gone. Expunge BEFORE the block exits/commits so they stay
        # readable on the detached instance; after the commit would be too late.
        if user is not None:
            db.expunge(user)
        return user


async def _close_busy(websocket: WebSocket) -> None:
    """Answer a handshake the database could not serve with 1013, not an auth failure.

    RFC 6455 section 7.4.1 / IANA close code 1013 "Try Again Later": the client backs off and
    retries instead of treating the refusal as bad credentials (4003).
    """
    logger.warning("Refused a WebSocket handshake: the database is overloaded")
    with contextlib.suppress(Exception):
        await websocket.close(code=ws_admission.TRY_AGAIN_LATER_CLOSE, reason="Server busy")


async def _authenticate_in_pool(token: str, websocket: WebSocket) -> User | None:
    """:func:`_authenticate_in_session` off the loop; an overload closes 1013 and raises ``_BusyError``."""
    try:
        return await run_in_threadpool(_authenticate_in_session, token, websocket)
    except OVERLOAD_EXCEPTION_CLASSES as exc:
        if overload_cause(exc) is None:
            raise
        await _close_busy(websocket)
        raise _BusyError from exc


class _BusyError(Exception):
    """The handshake was answered 1013 because the database could not serve it."""


async def authenticate_handshake(websocket: WebSocket) -> tuple[User, str | None] | None:
    """Authenticate an accepted socket by cookie, else by a first ``authenticate`` frame.

    Returns ``(user, token)``, or ``None`` after closing the socket with the refusal's code.
    """
    token = websocket.cookies.get("access_token")
    try:
        user = await _authenticate_in_pool(token, websocket) if token else None
        if user:
            return user, token
        raw = await asyncio.wait_for(websocket.receive_text(), timeout=10.0)
        data = json.loads(raw)
        if data.get("type") != "authenticate" or not data.get("token"):
            await websocket.close(code=4001, reason="Authentication required")
            return None
        auth_token = data["token"]
        user = await _authenticate_in_pool(auth_token, websocket)
        if not user:
            await websocket.close(code=4003, reason="Invalid token")
            return None
        return user, auth_token
    except _BusyError:
        return None
    except TimeoutError:
        await websocket.close(code=4001, reason="Authentication timeout")
    except (json.JSONDecodeError, WebSocketDisconnect):
        with contextlib.suppress(Exception):
            await websocket.close(code=4002, reason="Invalid message")
    except Exception:  # per-connection boundary: any handshake failure closes this socket only
        logger.exception("WebSocket authentication failed unexpectedly")
        with contextlib.suppress(Exception):
            await websocket.close(code=4003, reason="Authentication error")
    return None
