"""The internal control service over a real gRPC channel (issue #69), no database.

The refusals that need no row (secret, malformed token, token of another engine) run the real
token check; the paths past it replace the database work with recorders, because their
state-transition half is covered against Postgres in ``test_live_heartbeat.py``.
"""

from __future__ import annotations

import contextlib
import time
from concurrent.futures import ThreadPoolExecutor

import grpc
import pytest
import pytest_asyncio
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from grpc import aio

from app.engine_client._gen import engine_pb2 as pb
from app.engine_client._gen import engine_pb2_grpc as pb_grpc
from app.internal_rpc import auth
from app.internal_rpc import servicer as servicer_mod
from app.internal_rpc.auth import InternalSecretInterceptor
from app.internal_rpc.server import build_server
from app.internal_rpc.servicer import LiveControlServicer
from app.services.live import tokens
from app.services.live.tokens import LiveTokenClaims

pytestmark = pytest.mark.unit

SECRET = "s3cret-value"
ENGINE = "engine-a"
SID = "0190c9a2-0000-7000-8000-0000000000aa"


class _Db:
    commits = 0

    def commit(self) -> None:
        self.commits += 1


class _Scope:
    """Stands in for ``session_scope``: one fake session per call."""

    def __init__(self) -> None:
        self.db = _Db()

    @contextlib.contextmanager
    def __call__(self):
        yield self.db


@pytest.fixture
def scope() -> _Scope:
    return _Scope()


@pytest_asyncio.fixture
async def channel(scope):
    executor = ThreadPoolExecutor(max_workers=2)
    server = build_server(SECRET, LiveControlServicer(ENGINE, executor, scope), 4)
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    async with aio.insecure_channel(f"127.0.0.1:{port}") as ch:
        yield ch
    await server.stop(None)
    executor.shutdown(wait=True)


def _auth(secret: str = SECRET) -> tuple[tuple[str, str], ...]:
    return (("authorization", f"Bearer {secret}"),)


def _claims(**override) -> LiveTokenClaims:
    now = int(time.time())
    values = {
        "sub": "u-1", "sid": SID, "fid": "f-1", "eng": ENGINE, "jti": "j-1", "iat": now,
        "nbf": now, "exp": now + 60, "lang": "en", "engs": ("parakeet",), "max_s": 7200,
        "vp": True, "idp": "name_unconfirmed", "txt": "live", "fk": "ab" * 16,
    }  # fmt: skip
    return LiveTokenClaims(**{**values, **override})


async def _code(call) -> grpc.StatusCode:
    with pytest.raises(aio.AioRpcError) as caught:
        await call
    return caught.value.code()


def _heartbeat(channel, token: str = "tok", metadata=None):
    stub = pb_grpc.LiveControlServiceStub(channel)
    return stub.Heartbeat(
        pb.HeartbeatRequest(session_token=token, duration_s=1.0), metadata=metadata, timeout=5
    )


@pytest.mark.asyncio
async def test_a_call_without_the_secret_is_unauthenticated(channel):
    assert await _code(_heartbeat(channel)) == grpc.StatusCode.UNAUTHENTICATED


@pytest.mark.asyncio
async def test_a_call_with_the_wrong_secret_is_unauthenticated(channel):
    assert await _code(_heartbeat(channel, metadata=_auth("other"))) == (
        grpc.StatusCode.UNAUTHENTICATED
    )


@pytest.mark.asyncio
async def test_the_secret_is_checked_before_a_streaming_method_too(channel):
    stub = pb_grpc.LiveControlServiceStub(channel)
    call = stub.GetProfileCentroids(pb.GetProfileCentroidsRequest(session_token="t"), timeout=5)
    with pytest.raises(aio.AioRpcError) as caught:
        async for _ in call:
            pass
    assert caught.value.code() == grpc.StatusCode.UNAUTHENTICATED


@pytest.mark.asyncio
async def test_a_method_this_lane_does_not_serve_is_unimplemented_after_the_secret(channel):
    stub = pb_grpc.LiveControlServiceStub(channel)
    call = stub.Checkpoint(pb.CheckpointRequest(session_token="t"), metadata=_auth(), timeout=5)
    assert await _code(call) == grpc.StatusCode.UNIMPLEMENTED


@pytest.mark.asyncio
async def test_a_valid_secret_with_a_garbage_token_is_permission_denied(
    channel, tmp_path, monkeypatch
):
    key = Ed25519PrivateKey.generate()
    path = tmp_path / "k.pem"
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    monkeypatch.setenv(tokens.KEY_FILE_ENV, str(path))
    monkeypatch.setattr(tokens, "_cached", None)
    code = await _code(_heartbeat(channel, "not.a.jwt", _auth()))
    assert code == grpc.StatusCode.PERMISSION_DENIED


@pytest.mark.asyncio
async def test_a_token_minted_for_another_engine_is_permission_denied(
    channel, tmp_path, monkeypatch
):
    path = tmp_path / "k.pem"
    path.write_bytes(
        Ed25519PrivateKey.generate().private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    monkeypatch.setenv(tokens.KEY_FILE_ENV, str(path))
    monkeypatch.setattr(tokens, "_cached", None)
    token = tokens.mint_live_token(_claims(eng="engine-b"))
    # The real check runs; it refuses on `eng` before any row is read.
    assert await _code(_heartbeat(channel, token, _auth())) == grpc.StatusCode.PERMISSION_DENIED


@pytest.mark.asyncio
async def test_a_good_heartbeat_is_answered_ok_and_records_the_duration(
    channel, scope, monkeypatch
):
    seen: dict[str, object] = {}
    monkeypatch.setattr(auth, "require_session", lambda db, tok, eng, states=None: _claims())

    def record(db, claims, duration_s):
        seen.update(db=db, sid=claims.sid, duration=duration_s)

    monkeypatch.setattr(servicer_mod.heartbeat_service, "record_heartbeat", record)
    reply = await _heartbeat(channel, "tok", _auth())
    assert isinstance(reply, pb.HeartbeatResponse)
    assert (seen["sid"], seen["duration"]) == (SID, 1.0)


@pytest.mark.asyncio
async def test_a_refused_heartbeat_is_permission_denied_and_keeps_the_move_to_ending(
    channel, scope, monkeypatch
):
    monkeypatch.setattr(auth, "require_session", lambda db, tok, eng, states=None: _claims())
    monkeypatch.setattr(
        servicer_mod.heartbeat_service, "record_heartbeat", lambda db, c, d: "max_duration"
    )
    call = _heartbeat(channel, "tok", _auth())
    with pytest.raises(aio.AioRpcError) as caught:
        await call
    assert caught.value.code() == grpc.StatusCode.PERMISSION_DENIED
    assert caught.value.details() == "max_duration"
    assert scope.db.commits == 1


@pytest.mark.asyncio
async def test_a_heartbeat_that_outruns_its_deadline_is_deadline_exceeded(channel, monkeypatch):
    monkeypatch.setattr(servicer_mod, "HEARTBEAT_TIMEOUT_S", 0.05)
    monkeypatch.setattr(auth, "require_session", lambda db, tok, eng, states=None: _claims())
    monkeypatch.setattr(
        servicer_mod.heartbeat_service, "record_heartbeat", lambda db, c, d: time.sleep(0.5)
    )
    assert await _code(_heartbeat(channel, "tok", _auth())) == grpc.StatusCode.DEADLINE_EXCEEDED


@pytest.mark.asyncio
async def test_session_ended_calls_the_finalise_handler_with_the_session_row(channel, monkeypatch):
    row = object()
    got: dict[str, object] = {}
    monkeypatch.setattr(auth, "require_session", lambda db, tok, eng, states=None: _claims())
    monkeypatch.setattr(
        servicer_mod.q, "get_session_by_uuid_in_states", lambda db, sid, states: row
    )

    def handle(db, session, request):
        got.update(session=session, reason=request.reason)
        return True

    monkeypatch.setattr(servicer_mod, "handle_session_ended", handle)
    stub = pb_grpc.LiveControlServiceStub(channel)
    reply = await stub.SessionEnded(
        pb.SessionEndedRequest(session_token="tok", reason="client_stop"),
        metadata=_auth(),
        timeout=5,
    )
    assert isinstance(reply, pb.SessionEndedResponse)
    assert got == {"session": row, "reason": "client_stop"}


@pytest.mark.asyncio
async def test_session_ended_for_a_session_that_is_gone_is_permission_denied(channel, monkeypatch):
    monkeypatch.setattr(auth, "require_session", lambda db, tok, eng, states=None: _claims())
    monkeypatch.setattr(
        servicer_mod.q, "get_session_by_uuid_in_states", lambda db, sid, states: None
    )
    stub = pb_grpc.LiveControlServiceStub(channel)
    call = stub.SessionEnded(
        pb.SessionEndedRequest(session_token="tok"), metadata=_auth(), timeout=5
    )
    assert await _code(call) == grpc.StatusCode.PERMISSION_DENIED


def test_an_interceptor_without_a_secret_cannot_be_built():
    with pytest.raises(ValueError, match="empty"):
        InternalSecretInterceptor("")


def test_a_secret_compare_does_not_accept_a_prefix_or_a_different_scheme():
    allowed = InternalSecretInterceptor(SECRET)._allowed
    assert allowed((("authorization", f"Bearer {SECRET}"),))
    assert not allowed((("authorization", f"Bearer {SECRET}x"),))
    assert not allowed((("authorization", f"Basic {SECRET}"),))
    assert not allowed((("x-authorization", f"Bearer {SECRET}"),))
    assert not allowed(None)


@pytest.mark.asyncio
async def test_the_server_refuses_to_start_without_an_internal_secret(monkeypatch):
    from app.internal_rpc import server as server_mod

    monkeypatch.setattr(server_mod, "engine_secret", lambda: None)
    with pytest.raises(RuntimeError, match="refusing to serve"):
        await server_mod.serve()
