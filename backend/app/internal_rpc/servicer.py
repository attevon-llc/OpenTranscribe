"""The ``LiveControlService`` the engine calls during a live session (issue #69).

Thin handlers: check the token, open one database session, call a service, map the outcome to a
gRPC status. The blocking SQLAlchemy work runs on a bounded thread pool so the event loop never
waits on the database, and every call has a deadline.

Status mapping, one for every refusal so a caller learns nothing about which check failed:

* ``PERMISSION_DENIED``: the call names no engine, the token is invalid, names another engine
  than the caller, or its session is over, or the session may not go on. The engine ends the
  session ``revoked``.
* ``DEADLINE_EXCEEDED``: the work outran the server's own bound.
* ``UNAVAILABLE``: the speaker index cannot be read right now (retryable).
* ``FAILED_PRECONDITION`` and ``INVALID_ARGUMENT``: see :mod:`app.internal_rpc.profile_control`;
  a checkpoint outside its bounds is also ``INVALID_ARGUMENT``.
"""

from __future__ import annotations

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager
from typing import TYPE_CHECKING
from typing import TypeVar
from typing import override

import grpc
from grpc import aio

from app.db.session_utils import session_scope
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client._gen import engine_pb2_grpc as pb_grpc
from app.internal_rpc import auth
from app.internal_rpc import profile_control
from app.internal_rpc.live_control import checkpoint_from_proto
from app.internal_rpc.live_control import handle_session_ended
from app.models.live_session import CONTROL_STATES
from app.services.live import bands
from app.services.live import checkpoints
from app.services.live import heartbeat as heartbeat_service
from app.services.live import profile_scope
from app.services.live import session_queries as q
from app.services.live.tokens import LiveTokenError
from app.services.opensearch_service.client import OpenSearchUnavailableError

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from collections.abc import Awaitable
    from collections.abc import Callable

    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

T = TypeVar("T")

HEARTBEAT_TIMEOUT_S = 5.0
#: One insert and one update of the session row.
CHECKPOINT_TIMEOUT_S = 10.0
#: Finalising writes the draft and hands the recording to the pipeline.
SESSION_ENDED_TIMEOUT_S = 60.0
#: Building a scope reads the owner's accessible profiles and their voiceprint rows.
SCOPE_TIMEOUT_S = 30.0
#: One slice of voiceprints: one ``mget`` of 1 000 profiles and normalising them.
CENTROID_CHUNK_TIMEOUT_S = 30.0
VALIDATE_TIMEOUT_S = 30.0
#: ``SessionEnded`` is idempotent, so a retry after the session is over is answered, not refused.
ENDED_OK_STATES = (*CONTROL_STATES, "ended")


class LiveControlServicer(pb_grpc.LiveControlServiceServicer):
    """The engine's calls into the API: liveness, the end of a session and the voiceprint scope."""

    def __init__(
        self,
        executor: ThreadPoolExecutor,
        session_factory: Callable[[], AbstractContextManager[Session]] = session_scope,
    ) -> None:
        """A servicer for every engine of the deployment.

        A call's token must name the engine the call comes from (``auth.caller_engine``), so
        each engine of a fleet talks about its own sessions only.

        Args:
            executor: The bounded pool the database work runs on.
            session_factory: Opens one database session per call (commits on success).
        """
        self._executor = executor
        self._session_factory = session_factory

    async def _in_pool(self, call: Callable[[], T], timeout_s: float) -> T:
        """Run ``call`` on the bounded pool, bounded by ``timeout_s``."""
        loop = asyncio.get_running_loop()
        return await asyncio.wait_for(loop.run_in_executor(self._executor, call), timeout_s)

    @staticmethod
    async def _caller(context: aio.ServicerContext) -> str:
        """The calling engine's name; a call that names none is refused like a bad token."""
        engine = auth.caller_engine(context.invocation_metadata())
        if engine is None:
            await context.abort(grpc.StatusCode.PERMISSION_DENIED, auth.REFUSAL_DETAIL)
            raise AssertionError(
                "unreachable: abort raises"
            )  # pragma: no cover - abort() raises, so this line is never reached
        return engine

    async def _run(self, work: Callable[[Session], T], timeout_s: float) -> T:
        """Run ``work`` with one session on the pool, bounded by ``timeout_s``."""

        def call() -> T:
            with self._session_factory() as db:
                return work(db)

        return await self._in_pool(call, timeout_s)

    @override
    async def Heartbeat(
        self, request: pb.HeartbeatRequest, context: aio.ServicerContext
    ) -> pb.HeartbeatResponse:
        """The session is open: touch it, or refuse so the engine ends it."""
        engine = await self._caller(context)

        def work(db: Session) -> str | None:
            claims = auth.require_session(db, request.session_token, engine)
            refusal = heartbeat_service.record_heartbeat(db, claims, request.duration_s)
            if refusal is not None:
                db.commit()  # keep the move to ``ending``; the scope would roll back on raise
            return refusal

        refusal = await self._guarded(work, HEARTBEAT_TIMEOUT_S, context)
        if refusal is not None:
            await context.abort(grpc.StatusCode.PERMISSION_DENIED, refusal)
        return pb.HeartbeatResponse()

    @override
    async def SessionEnded(
        self, request: pb.SessionEndedRequest, context: aio.ServicerContext
    ) -> pb.SessionEndedResponse:
        """The engine reports the session over; finalise it once."""
        engine = await self._caller(context)

        def work(db: Session) -> None:
            claims = auth.require_session(db, request.session_token, engine, ENDED_OK_STATES)
            row = q.get_session_by_uuid_in_states(db, claims.sid, ENDED_OK_STATES)
            if row is None:
                raise LiveTokenError("live session vanished")
            handle_session_ended(db, row, request)

        await self._guarded(work, SESSION_ENDED_TIMEOUT_S, context)
        return pb.SessionEndedResponse()

    @override
    async def Checkpoint(
        self, request: pb.CheckpointRequest, context: aio.ServicerContext
    ) -> pb.CheckpointResponse:
        """Keep the segments and archive state the engine reports; a repeat of a ``seq`` is a no-op."""
        engine = await self._caller(context)

        def work(db: Session) -> None:
            claims = auth.require_session(db, request.session_token, engine)
            checkpoints.record_checkpoint(db, claims.sid, checkpoint_from_proto(request))

        await self._guarded(work, CHECKPOINT_TIMEOUT_S, context)
        return pb.CheckpointResponse()

    async def _guarded(
        self, work: Callable[[Session], T], timeout_s: float, context: aio.ServicerContext
    ) -> T:
        """:meth:`_run` with the token and deadline failures mapped to statuses."""
        return await self._aborting(self._run(work, timeout_s), context)

    @staticmethod
    async def _aborting(pending: Awaitable[T], context: aio.ServicerContext) -> T:
        """Await ``pending``; a refusal or a bound that was hit becomes the call's status."""
        try:
            return await pending
        except LiveTokenError:
            await context.abort(grpc.StatusCode.PERMISSION_DENIED, auth.REFUSAL_DETAIL)
        except checkpoints.InvalidCheckpointError as exc:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
        except TimeoutError:
            await context.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "the API took too long")
        except (OpenSearchUnavailableError, profile_scope.ProfileScopeUnavailableError):
            await context.abort(grpc.StatusCode.UNAVAILABLE, "the voiceprint index is unavailable")
        raise AssertionError(
            "unreachable: abort raises"
        )  # pragma: no cover - abort() raises, so this line is never reached

    async def _scope(
        self, token: str, timeout_s: float, context: aio.ServicerContext
    ) -> profile_scope.ProfileScope | None:
        """The scope of the session ``token`` names; ``None`` when voiceprints are not allowed."""
        engine = await self._caller(context)

        def work(db: Session) -> profile_scope.ProfileScope | None:
            claims = auth.require_session(db, token, engine)
            return profile_scope.scope_for(db, claims)

        return await self._guarded(work, timeout_s, context)

    async def _pin(self, timeout_s: float, context: aio.ServicerContext) -> profile_scope.ModelPin:
        """The embedding model of the index (cached read, no database session held)."""
        return await self._aborting(self._in_pool(profile_scope.model_pin, timeout_s), context)

    @override
    async def GetProfileCentroids(
        self, request: pb.GetProfileCentroidsRequest, context: aio.ServicerContext
    ) -> AsyncIterator[pb.GetProfileCentroidsResponse]:
        """Stream the voiceprints the token's session may match against.

        The scope comes from the session the token names; the request only narrows it.
        """
        scope = await self._scope(request.session_token, SCOPE_TIMEOUT_S, context)
        if scope is None:
            await context.abort(
                grpc.StatusCode.FAILED_PRECONDITION, "voiceprints are not allowed for this session"
            )
            raise AssertionError(
                "unreachable: abort raises"
            )  # pragma: no cover - abort() raises, so this line is never reached
        try:
            only = profile_control.parse_profile_uuids(request.profile_uuids)
        except profile_control.InvalidProfileRequestError as exc:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
        pin = await self._pin(SCOPE_TIMEOUT_S, context)
        version = profile_scope.scope_version(scope, pin)
        chunks = profile_scope.iter_centroids(scope, only)
        first = True
        while True:
            chunk = await self._aborting(
                self._in_pool(lambda: next(chunks, None), CENTROID_CHUNK_TIMEOUT_S), context
            )
            if chunk is None:
                return
            yield profile_control.centroid_message(
                chunk,
                scope=scope,
                version=version,
                pin=pin,
                bands=bands.live_bands() if first else None,
            )
            first = False

    @override
    async def ValidateIndexVersion(
        self, request: pb.ValidateIndexVersionRequest, context: aio.ServicerContext
    ) -> pb.ValidateIndexVersionResponse:
        """Whether a loaded index still equals the session's scope, and may still be used."""
        scope = await self._scope(request.session_token, VALIDATE_TIMEOUT_S, context)
        if scope is None:
            return profile_control.voiceprints_denied_reply()
        pin = await self._pin(VALIDATE_TIMEOUT_S, context)
        return profile_control.index_reply(scope, pin, request.scope_version)
