"""``GetProfileCentroids`` and ``ValidateIndexVersion`` over a real gRPC channel (issue #69).

No database and no OpenSearch: the token check and the scope are replaced by recorders at the
seams the servicer calls; the secret interceptor, the bounds, the streaming and the status
mapping are the real ones. The scope itself is tested against Postgres in
``test_live_profile_scope.py``.
"""

from __future__ import annotations

import threading
import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime

import grpc
import pytest
import pytest_asyncio

from app.engine_client._gen import engine_pb2 as pb
from app.engine_client._gen import engine_pb2_grpc as pb_grpc
from app.internal_rpc import auth as rpc_auth
from app.internal_rpc import servicer as servicer_mod
from app.services.live import profile_scope as ps
from app.services.live.profile_scope_queries import ProfileRef
from app.services.live.tokens import LiveTokenError
from app.services.opensearch_service.client import OpenSearchUnavailableError
from tests.unit.live._internal_rpc_harness import FakeScope
from tests.unit.live._internal_rpc_harness import auth
from tests.unit.live._internal_rpc_harness import claims
from tests.unit.live._internal_rpc_harness import code_of
from tests.unit.live._internal_rpc_harness import serving
from tests.unit.live._internal_rpc_harness import stream_code_of

pytestmark = pytest.mark.unit

PIN = ps.ModelPin("wespeaker", "rev-1", "fp32")
STAMP = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
SCOPE = ps.ProfileScope("owner:-", (ProfileRef(1, uuid_pkg.UUID(int=1), STAMP),))


@pytest_asyncio.fixture
async def channel():
    async with serving(FakeScope()) as ch:
        yield ch


@pytest.fixture(autouse=True)
def _seams(monkeypatch):
    """A valid token, the scope above, no read of the speaker index revision."""
    monkeypatch.setattr(rpc_auth, "require_session", lambda db, tok, eng, states=None: claims())
    monkeypatch.setattr(servicer_mod.profile_scope, "model_pin", lambda: PIN)
    monkeypatch.setattr(servicer_mod.profile_scope, "scope_for", lambda db, c: SCOPE)


def _chunks(*chunks: ps.CentroidChunk):
    seen: dict[str, object] = {}

    def iterate(scope, only=None):
        seen.update(scope=scope, only=only)
        yield from chunks

    return iterate, seen


def _row(n: int) -> ps.CentroidRow:
    return ps.CentroidRow(uuid_pkg.UUID(int=n).bytes, n, bytes(1024))


def _centroids(channel, *, uuids=(), token="tok", metadata=None):
    stub = pb_grpc.LiveControlServiceStub(channel)
    request = pb.GetProfileCentroidsRequest(session_token=token, profile_uuids=list(uuids))
    return stub.GetProfileCentroids(
        request, metadata=auth() if metadata is None else metadata, timeout=5
    )


async def _collect(call) -> list[pb.GetProfileCentroidsResponse]:
    return [message async for message in call]


@pytest.mark.asyncio
async def test_the_scope_is_streamed_with_its_metadata_and_the_bands_on_the_first_only(
    channel, monkeypatch
):
    iterate, _ = _chunks(
        ps.CentroidChunk((_row(1), _row(2)), (), last=False),
        ps.CentroidChunk((_row(3),), (), last=False),
        ps.CentroidChunk((), (uuid_pkg.UUID(int=9).bytes,), last=True),
    )
    monkeypatch.setattr(servicer_mod.profile_scope, "iter_centroids", iterate)

    messages = await _collect(_centroids(channel))

    assert [len(m.rows) for m in messages] == [2, 1, 0]
    assert [m.last for m in messages] == [False, False, True]
    assert messages[-1].not_visible == [uuid_pkg.UUID(int=9).bytes]
    for m in messages:
        assert (m.scope_key, m.embedding_model, m.model_revision, m.math) == (
            "owner:-",
            "wespeaker",
            "rev-1",
            "fp32",
        )
        assert m.scope_version == ps.scope_version(SCOPE, PIN)
    assert messages[0].HasField("bands") and not messages[1].HasField("bands")
    assert messages[0].bands.hold_ticks == 3
    assert 0 < messages[0].bands.medium < messages[0].bands.high <= 1.0


@pytest.mark.asyncio
async def test_the_request_can_only_narrow_the_scope_it_cannot_name_one(channel, monkeypatch):
    seen_claims: dict[str, str] = {}
    monkeypatch.setattr(
        servicer_mod.profile_scope,
        "scope_for",
        lambda db, c: seen_claims.update(sub=c.sub, sid=c.sid) or SCOPE,
    )
    iterate, seen = _chunks(ps.CentroidChunk((), (), last=True))
    monkeypatch.setattr(servicer_mod.profile_scope, "iter_centroids", iterate)
    wanted = uuid_pkg.UUID(int=1)

    await _collect(_centroids(channel, uuids=[wanted.bytes]))

    assert seen_claims == {"sub": "u-1", "sid": claims().sid}  # the scope is the token's
    assert seen["only"] == frozenset({wanted}) and seen["scope"] is SCOPE


@pytest.mark.asyncio
async def test_an_empty_request_asks_for_the_whole_scope(channel, monkeypatch):
    iterate, seen = _chunks(ps.CentroidChunk((), (), last=True))
    monkeypatch.setattr(servicer_mod.profile_scope, "iter_centroids", iterate)

    await _collect(_centroids(channel))

    assert seen["only"] is None


@pytest.mark.asyncio
async def test_a_session_that_may_not_use_voiceprints_is_failed_precondition(channel, monkeypatch):
    monkeypatch.setattr(servicer_mod.profile_scope, "scope_for", lambda db, c: None)

    assert await stream_code_of(_centroids(channel)) == grpc.StatusCode.FAILED_PRECONDITION


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [[b"short"], [b"x" * 17], [uuid_pkg.UUID(int=1).bytes, b""]])
async def test_a_profile_id_that_is_not_sixteen_bytes_is_invalid_argument(channel, bad):
    assert await stream_code_of(_centroids(channel, uuids=bad)) == grpc.StatusCode.INVALID_ARGUMENT


@pytest.mark.asyncio
async def test_naming_more_profiles_than_the_bound_is_invalid_argument(channel):
    too_many = [uuid_pkg.UUID(int=n).bytes for n in range(1, 5002)]

    assert (
        await stream_code_of(_centroids(channel, uuids=too_many))
        == grpc.StatusCode.INVALID_ARGUMENT
    )


@pytest.mark.asyncio
async def test_an_unreadable_index_is_unavailable_not_an_empty_answer(channel, monkeypatch):
    def broken(scope, only=None):
        yield from ()
        raise OpenSearchUnavailableError("down")

    monkeypatch.setattr(servicer_mod.profile_scope, "iter_centroids", broken)

    assert await stream_code_of(_centroids(channel)) == grpc.StatusCode.UNAVAILABLE


@pytest.mark.asyncio
async def test_a_chunk_that_outruns_its_bound_is_deadline_exceeded(channel, monkeypatch):
    monkeypatch.setattr(servicer_mod, "CENTROID_CHUNK_TIMEOUT_S", 0.05)

    release = threading.Event()

    def slow(scope, only=None):
        release.wait(5)
        yield ps.CentroidChunk((), (), last=True)

    monkeypatch.setattr(servicer_mod.profile_scope, "iter_centroids", slow)

    try:
        assert await stream_code_of(_centroids(channel)) == grpc.StatusCode.DEADLINE_EXCEEDED
    finally:
        release.set()


@pytest.mark.asyncio
async def test_an_unknown_model_revision_is_unavailable(channel, monkeypatch):
    def unknown():
        raise ps.ProfileScopeUnavailableError("no revision")

    monkeypatch.setattr(servicer_mod.profile_scope, "model_pin", unknown)

    assert await stream_code_of(_centroids(channel)) == grpc.StatusCode.UNAVAILABLE


@pytest.mark.asyncio
async def test_a_token_that_is_refused_gets_no_stream_and_no_scope_work(channel, monkeypatch):
    def refuse(db, tok, eng, states=None):
        raise LiveTokenError("nope")

    reached: list[int] = []

    def reach(db, c):
        reached.append(1)
        return SCOPE

    monkeypatch.setattr(rpc_auth, "require_session", refuse)
    monkeypatch.setattr(servicer_mod.profile_scope, "scope_for", reach)

    assert await stream_code_of(_centroids(channel)) == grpc.StatusCode.PERMISSION_DENIED
    assert reached == []


@pytest.mark.asyncio
async def test_a_call_without_the_secret_never_reaches_the_token_check(channel, monkeypatch):
    reached: list[int] = []

    def reach(*args, **kwargs):
        reached.append(1)
        return claims()

    monkeypatch.setattr(rpc_auth, "require_session", reach)

    assert await stream_code_of(_centroids(channel, metadata=())) == grpc.StatusCode.UNAUTHENTICATED
    assert reached == []


def _validate(channel, version: bytes, metadata=None):
    stub = pb_grpc.LiveControlServiceStub(channel)
    return stub.ValidateIndexVersion(
        pb.ValidateIndexVersionRequest(session_token="tok", scope_version=version),
        metadata=auth() if metadata is None else metadata,
        timeout=5,
    )


@pytest.mark.asyncio
async def test_an_index_at_the_current_version_is_current(channel):
    reply = await _validate(channel, ps.scope_version(SCOPE, PIN))

    assert (reply.current, reply.voiceprints_allowed) == (True, True)


@pytest.mark.asyncio
@pytest.mark.parametrize("stale", [b"", b"\x00" * 16, b"short"])
async def test_an_index_at_another_version_is_not_current(channel, stale):
    reply = await _validate(channel, stale)

    assert (reply.current, reply.voiceprints_allowed) == (False, True)


@pytest.mark.asyncio
async def test_when_voiceprints_are_no_longer_allowed_nothing_is_current(channel, monkeypatch):
    monkeypatch.setattr(servicer_mod.profile_scope, "scope_for", lambda db, c: None)

    reply = await _validate(channel, ps.scope_version(SCOPE, PIN))

    assert (reply.current, reply.voiceprints_allowed) == (False, False)


@pytest.mark.asyncio
async def test_validate_without_the_secret_is_unauthenticated(channel):
    assert await code_of(_validate(channel, b"", metadata=())) == grpc.StatusCode.UNAUTHENTICATED


@pytest.mark.asyncio
async def test_validate_with_a_refused_token_is_permission_denied(channel, monkeypatch):
    def refuse(db, tok, eng, states=None):
        raise LiveTokenError("nope")

    monkeypatch.setattr(rpc_auth, "require_session", refuse)

    assert await code_of(_validate(channel, b"")) == grpc.StatusCode.PERMISSION_DENIED


@pytest.mark.asyncio
async def test_validate_that_outruns_its_deadline_is_deadline_exceeded(channel, monkeypatch):
    monkeypatch.setattr(servicer_mod, "VALIDATE_TIMEOUT_S", 0.05)

    release = threading.Event()

    def slow_scope(db, c):
        release.wait(5)
        return SCOPE

    monkeypatch.setattr(servicer_mod.profile_scope, "scope_for", slow_scope)

    try:
        assert await code_of(_validate(channel, b"")) == grpc.StatusCode.DEADLINE_EXCEEDED
    finally:
        release.set()
