"""The internal control service over a real gRPC channel (issue #69), no database.

The refusals that need no row (secret, malformed token, token of another engine) run the real
token check; the paths past it replace the database work with recorders, because their
state-transition half is covered against Postgres in ``test_live_heartbeat.py``.
"""

from __future__ import annotations

import time

import grpc
import pytest
import pytest_asyncio
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from grpc import aio

from app.engine_client._gen import engine_pb2 as pb
from app.engine_client._gen import engine_pb2_grpc as pb_grpc
from app.internal_rpc import auth as rpc_auth
from app.internal_rpc import servicer as servicer_mod
from app.internal_rpc.auth import InternalSecretInterceptor
from app.services.live import tokens
from tests.unit.live._internal_rpc_harness import SECRET
from tests.unit.live._internal_rpc_harness import SID
from tests.unit.live._internal_rpc_harness import FakeScope
from tests.unit.live._internal_rpc_harness import auth
from tests.unit.live._internal_rpc_harness import claims
from tests.unit.live._internal_rpc_harness import code_of
from tests.unit.live._internal_rpc_harness import serving

pytestmark = pytest.mark.unit


@pytest.fixture
def scope() -> FakeScope:
    return FakeScope()


@pytest_asyncio.fixture
async def channel(scope):
    async with serving(scope) as ch:
        yield ch


_auth = auth
_claims = claims
_code = code_of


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
async def test_each_engine_of_a_fleet_is_checked_as_itself(channel, monkeypatch):
    """One API serves every engine: a call's token is checked against the engine that sent it."""
    checked: list[str] = []

    def require(db, tok, eng, states=None):
        checked.append(eng)
        return _claims(eng=eng)

    monkeypatch.setattr(rpc_auth, "require_session", require)
    monkeypatch.setattr(servicer_mod.heartbeat_service, "record_heartbeat", lambda db, c, d: None)
    await _heartbeat(channel, "tok", _auth(engine="ot-engine"))
    await _heartbeat(channel, "tok", _auth(engine="ot-engine-b"))
    assert checked == ["ot-engine", "ot-engine-b"]


@pytest.mark.asyncio
async def test_a_call_that_names_no_engine_is_permission_denied_before_any_check(
    channel, monkeypatch
):
    checked: list[str] = []
    monkeypatch.setattr(
        rpc_auth, "require_session", lambda db, tok, eng, states=None: checked.append(eng)
    )
    for metadata in (_auth(engine=None), _auth(engine="")):
        assert await _code(_heartbeat(channel, "tok", metadata)) == (
            grpc.StatusCode.PERMISSION_DENIED
        )
    assert checked == []


@pytest.mark.asyncio
async def test_a_good_heartbeat_is_answered_ok_and_records_the_duration(
    channel, scope, monkeypatch
):
    seen: dict[str, object] = {}
    monkeypatch.setattr(rpc_auth, "require_session", lambda db, tok, eng, states=None: _claims())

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
    monkeypatch.setattr(rpc_auth, "require_session", lambda db, tok, eng, states=None: _claims())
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
    monkeypatch.setattr(rpc_auth, "require_session", lambda db, tok, eng, states=None: _claims())
    monkeypatch.setattr(
        servicer_mod.heartbeat_service, "record_heartbeat", lambda db, c, d: time.sleep(0.5)
    )
    assert await _code(_heartbeat(channel, "tok", _auth())) == grpc.StatusCode.DEADLINE_EXCEEDED


@pytest.mark.asyncio
async def test_session_ended_calls_the_finalise_handler_with_the_session_row(channel, monkeypatch):
    row = object()
    got: dict[str, object] = {}
    monkeypatch.setattr(rpc_auth, "require_session", lambda db, tok, eng, states=None: _claims())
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
    monkeypatch.setattr(rpc_auth, "require_session", lambda db, tok, eng, states=None: _claims())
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
