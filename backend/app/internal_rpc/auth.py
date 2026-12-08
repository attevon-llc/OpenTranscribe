"""Who may call the internal control service (plan section 3.5).

Two checks, in this order, and a call must pass both:

1. :class:`InternalSecretInterceptor`: ``authorization: Bearer <secret>`` is the internal secret
   every engine call carries (``engine_client.http_auth``). Compared in constant time
   (``hmac.compare_digest``). With no secret configured nothing is allowed.
2. :func:`require_session`: the live token the call carries is one this deployment signed, names
   a session still in a state the engine may talk about, and names the engine that is calling.
   The caller is the engine the call's ``ot-engine-name`` metadata names (:func:`caller_engine`,
   the engine's ``live.engine_name``): one API serves every engine of a deployment, and a token
   minted for one engine is refused when another presents it. Every engine holds the same
   internal secret, so the name binds a token to its engine; it does not authenticate the engine.

gRPC docs: https://grpc.github.io/grpc/python/grpc_asyncio.html (``ServerInterceptor``).
"""

from __future__ import annotations

import hmac
from typing import TYPE_CHECKING
from typing import Any

import grpc
from grpc import aio

from app.models.live_session import CONTROL_STATES
from app.services.live.tokens import verify_live_token_for_control

if TYPE_CHECKING:
    from collections.abc import Awaitable
    from collections.abc import Callable

    from sqlalchemy.orm import Session

    from app.services.live.tokens import LiveTokenClaims

#: One message for every token failure: a caller learns nothing about which check failed.
REFUSAL_DETAIL = "live token rejected"
#: The call metadata naming the calling engine (``ENGINE_NAME_HEADER`` in the engine's live.rs).
ENGINE_NAME_HEADER = "ot-engine-name"
UNAUTHENTICATED_MESSAGE = "internal secret missing or wrong"


def caller_engine(metadata: Any) -> str | None:
    """The engine a call comes from, as its ``ot-engine-name`` metadata names it; ``None`` if unnamed."""
    for key, value in metadata or ():
        if key == ENGINE_NAME_HEADER:
            name = value.decode() if isinstance(value, bytes) else str(value)
            return name or None
    return None


def require_session(
    db: Session,
    token: str,
    engine_id: str,
    states: tuple[str, ...] = CONTROL_STATES,
) -> LiveTokenClaims:
    """The claims of ``token`` when it is valid for a call from ``engine_id``.

    Args:
        db: A session for the one state lookup.
        token: The call's ``session_token``.
        engine_id: The engine making the call (:func:`caller_engine`).
        states: The session states that count as alive for this call.

    Raises:
        LiveTokenError: A check failed (the message never carries the token).
    """
    return verify_live_token_for_control(db, token, engine_id, states)


class InternalSecretInterceptor(aio.ServerInterceptor):
    """Refuse every call that does not carry the internal secret, for every method."""

    def __init__(self, secret: str) -> None:
        """Keep the expected header value.

        Raises:
            ValueError: ``secret`` is empty (a server with no secret would allow every caller).
        """
        if not secret:
            raise ValueError("the internal secret is empty")
        self._expected = f"Bearer {secret}".encode()

    def _allowed(self, metadata: Any) -> bool:
        for key, value in metadata or ():
            if key == "authorization":
                got = value if isinstance(value, bytes) else str(value).encode()
                return hmac.compare_digest(got, self._expected)
        return False

    async def intercept_service(
        self,
        continuation: Callable[[grpc.HandlerCallDetails], Awaitable[grpc.RpcMethodHandler]],
        handler_call_details: grpc.HandlerCallDetails,
    ) -> grpc.RpcMethodHandler:
        """Pass the call on when it is authorised, else answer ``UNAUTHENTICATED``."""
        handler = await continuation(handler_call_details)
        if handler is None or self._allowed(handler_call_details.invocation_metadata):
            return handler
        return _deny(handler)


def _deny(handler: grpc.RpcMethodHandler) -> grpc.RpcMethodHandler:
    """A handler of the same shape as ``handler`` that refuses.

    The request and response codecs stay those of the real method, so the refusal is a normal
    status the client library decodes.
    """

    async def unary(_request: Any, context: aio.ServicerContext) -> None:
        await context.abort(grpc.StatusCode.UNAUTHENTICATED, UNAUTHENTICATED_MESSAGE)

    async def stream(_request: Any, context: aio.ServicerContext) -> Any:
        await context.abort(grpc.StatusCode.UNAUTHENTICATED, UNAUTHENTICATED_MESSAGE)
        yield  # makes this an async generator, which a response-streaming handler must be

    if handler.request_streaming:
        raise TypeError("the internal control service has no request-streaming method")
    build = (
        grpc.unary_stream_rpc_method_handler
        if handler.response_streaming
        else grpc.unary_unary_rpc_method_handler
    )
    return build(
        stream if handler.response_streaming else unary,
        request_deserializer=handler.request_deserializer,
        response_serializer=handler.response_serializer,
    )
