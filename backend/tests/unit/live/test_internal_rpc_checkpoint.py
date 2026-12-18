"""``Checkpoint`` over a real gRPC channel (issue #69), no database.

The secret interceptor, the bounds, the deadline and the status mapping are the real ones; the
token check and the row writes are recorders at the seams the servicer calls. What a stored
checkpoint does to the rows is tested against Postgres in ``test_live_checkpoints.py``.
"""

from __future__ import annotations

import time
from typing import Any

import grpc
import pytest
import pytest_asyncio

from app.engine_client._gen import engine_pb2 as pb
from app.engine_client._gen import engine_pb2_grpc as pb_grpc
from app.internal_rpc import auth as rpc_auth
from app.internal_rpc import servicer as servicer_mod
from app.services.live.checkpoints import MAX_SEGMENTS
from app.services.live.tokens import LiveTokenError
from tests.unit.live._internal_rpc_harness import SID
from tests.unit.live._internal_rpc_harness import FakeScope
from tests.unit.live._internal_rpc_harness import auth
from tests.unit.live._internal_rpc_harness import claims
from tests.unit.live._internal_rpc_harness import code_of
from tests.unit.live._internal_rpc_harness import serving

pytestmark = pytest.mark.unit


@pytest_asyncio.fixture
async def channel():
    async with serving(FakeScope()) as ch:
        yield ch


@pytest.fixture
def recorded(monkeypatch):
    """A valid token, and the calls ``record_checkpoint`` receives."""
    seen: list[tuple[str, Any]] = []

    def record(db, sid, checkpoint) -> bool:
        seen.append((sid, checkpoint))
        return True

    monkeypatch.setattr(rpc_auth, "require_session", lambda db, tok, eng, states=None: claims())
    monkeypatch.setattr(servicer_mod.checkpoints, "record_checkpoint", record)
    return seen


def _call(channel, request: pb.CheckpointRequest):
    return pb_grpc.LiveControlServiceStub(channel).Checkpoint(request, metadata=auth(), timeout=5)


def _segment(text: str, start: float, speaker: int | None = None) -> pb.LiveSegment:
    live = pb.LiveSegment(segment=pb.Segment(text=text, start_s=start, end_s=start + 1))
    if speaker is not None:
        live.speaker = speaker
    return live


@pytest.mark.asyncio
async def test_a_checkpoint_is_stored_with_its_segments_and_archive(channel, recorded):
    request = pb.CheckpointRequest(
        session_token="tok",
        seq=3,
        duration_s=90.0,
        live_segments=[_segment("a", 0.0, speaker=1), _segment("b", 1.0)],
        archive=pb.LiveArchive(
            object_key="live/f/audio.wav",
            upload_id="up-1",
            parts=[pb.ArchivePart(number=1, etag="e1", bytes=5_242_880)],
        ),
    )
    reply = await _call(channel, request)
    assert isinstance(reply, pb.CheckpointResponse)
    [(sid, checkpoint)] = recorded
    assert sid == SID
    assert (checkpoint.seq, checkpoint.duration_s) == (3, 90.0)
    assert [(s.text, s.speaker) for s in checkpoint.segments] == [("a", 1), ("b", None)]
    assert checkpoint.archive == {
        "object_key": "live/f/audio.wav",
        "upload_id": "up-1",
        "parts": [{"number": 1, "etag": "e1", "bytes": 5_242_880}],
    }


@pytest.mark.asyncio
async def test_a_checkpoint_without_an_archive_stores_none(channel, recorded):
    await _call(channel, pb.CheckpointRequest(session_token="tok", seq=1))
    assert recorded[0][1].archive is None


@pytest.mark.asyncio
@pytest.mark.parametrize("seq", [0, 2**31])
async def test_a_seq_outside_the_stored_range_is_invalid_argument(channel, recorded, seq):
    code = await code_of(_call(channel, pb.CheckpointRequest(session_token="tok", seq=seq)))
    assert code == grpc.StatusCode.INVALID_ARGUMENT
    assert recorded == []


@pytest.mark.asyncio
async def test_a_checkpoint_with_too_many_segments_is_invalid_argument(channel, recorded):
    segments = [_segment("x", float(i)) for i in range(MAX_SEGMENTS + 1)]
    request = pb.CheckpointRequest(session_token="tok", seq=1, live_segments=segments)
    assert await code_of(_call(channel, request)) == grpc.StatusCode.INVALID_ARGUMENT
    assert recorded == []


@pytest.mark.asyncio
async def test_a_refused_token_is_permission_denied_and_nothing_is_stored(
    channel, recorded, monkeypatch
):
    def refuse(db, tok, eng, states=None):
        raise LiveTokenError("no")

    monkeypatch.setattr(rpc_auth, "require_session", refuse)
    code = await code_of(_call(channel, pb.CheckpointRequest(session_token="tok", seq=1)))
    assert code == grpc.StatusCode.PERMISSION_DENIED
    assert recorded == []


@pytest.mark.asyncio
async def test_a_checkpoint_that_outruns_its_deadline_is_deadline_exceeded(channel, monkeypatch):
    monkeypatch.setattr(servicer_mod, "CHECKPOINT_TIMEOUT_S", 0.05)
    monkeypatch.setattr(rpc_auth, "require_session", lambda db, tok, eng, states=None: claims())
    monkeypatch.setattr(
        servicer_mod.checkpoints, "record_checkpoint", lambda db, sid, c: time.sleep(0.5)
    )
    code = await code_of(_call(channel, pb.CheckpointRequest(session_token="tok", seq=1)))
    assert code == grpc.StatusCode.DEADLINE_EXCEEDED
