"""``engine_client.cluster``: the one ``Embed.Cluster`` call, over the process's one
``EngineClient`` against an in-process engine on a real gRPC channel."""

from __future__ import annotations

import grpc
import numpy as np
import pytest
from google.protobuf import any_pb2
from google.protobuf import duration_pb2
from google.rpc import error_details_pb2
from google.rpc import status_pb2
from grpc_status import rpc_status

from app.engine_client import client as engine_client
from app.engine_client import cluster as cluster_mod
from app.engine_client import errors
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.cluster import cluster_rows
from app.engine_client.embed import Priority
from tests.unit.support._engine_fakes import FakeEngine
from tests.unit.support._engine_fakes import serve

pytestmark = pytest.mark.unit

ROWS = [[1.0, 0.0, 0.0], [0.9, 0.1, 0.0], [0.0, 0.0, 1.0], [0.0, 0.0, 0.0]]


@pytest.fixture
def engine(monkeypatch):
    """A fake engine, and ``cluster_rows`` wired to one real ``EngineClient`` pointed at it."""
    fake = FakeEngine()
    server, target = serve(fake)
    client = engine_client.EngineClient(target, headers=lambda: {"Authorization": "Bearer abc"})
    monkeypatch.setattr(cluster_mod, "get_client", lambda: client)
    monkeypatch.setattr(cluster_mod.time, "sleep", lambda s: None)
    yield fake
    client.close()
    server.stop(0)


def _labels(*labels: int, invalid: tuple[int, ...] = ()):
    return lambda chunks, context: pb.ClusterResponse(labels=list(labels), invalid_rows=invalid)


def _sent(chunks: list[pb.ClusterRequest]) -> tuple[list[bytes], np.ndarray]:
    ids = [i for chunk in chunks for i in chunk.ids]
    vectors = np.frombuffer(b"".join(c.vectors_f32le for c in chunks), dtype="<f4")
    return ids, vectors


def test_one_call_with_raw_threshold_row_ids_and_the_stamped_feature(engine):
    engine.cluster_script = _labels(0, 0, 1, 2, invalid=(3,))

    result = cluster_rows(ROWS, min_raw_cosine=0.75, priority=Priority.BACKFILL, deadline_s=5.0)

    assert result.labels == (0, 0, 1, 2)
    assert result.invalid_rows == frozenset({3})
    (chunks,) = engine.cluster_calls
    options = chunks[0].options
    assert options.dim == 3
    assert options.min_raw_cosine == pytest.approx(0.75)
    assert options.priority == pb.PRIORITY_BACKFILL
    assert list(options.required_features) == ["speakers.cluster"]
    ids, vectors = _sent(chunks)
    assert ids == [i.to_bytes(4, "big") for i in range(4)]
    np.testing.assert_array_equal(vectors.reshape(4, 3), np.asarray(ROWS, dtype=np.float32))


def test_a_large_partition_streams_in_chunks_with_the_options_on_the_first_only(
    engine, monkeypatch
):
    monkeypatch.setattr(cluster_mod, "CHUNK_BYTES", 2 * (3 * 4 + cluster_mod.ID_BYTES))
    engine.cluster_script = _labels(0, 0, 1, 2)

    cluster_rows(ROWS, min_raw_cosine=0.75, priority=Priority.INTERACTIVE, deadline_s=5.0)

    (chunks,) = engine.cluster_calls
    assert [len(c.ids) for c in chunks] == [2, 2]
    assert chunks[0].HasField("options")
    assert not chunks[1].HasField("options")
    ids, vectors = _sent(chunks)
    assert ids == [i.to_bytes(4, "big") for i in range(4)]
    np.testing.assert_array_equal(vectors.reshape(4, 3), np.asarray(ROWS, dtype=np.float32))


def test_an_engine_without_the_feature_is_refused_before_sending(engine):
    engine.features = [f for f in engine.features if f != "speakers.cluster"]

    with pytest.raises(errors.EngineFeatureMissingError):
        cluster_rows(ROWS, min_raw_cosine=0.75, priority=Priority.BACKFILL, deadline_s=5.0)
    assert engine.cluster_calls == []


def _busy_then(reply_after: int, labels: tuple[int, ...]):
    seen = {"calls": 0}

    def script(chunks, context):
        seen["calls"] += 1
        if seen["calls"] <= reply_after:
            packed = any_pb2.Any()
            packed.Pack(error_details_pb2.RetryInfo(retry_delay=duration_pb2.Duration(seconds=1)))
            context.abort_with_status(
                rpc_status.to_status(
                    status_pb2.Status(
                        code=grpc.StatusCode.RESOURCE_EXHAUSTED.value[0],
                        message="busy",
                        details=[packed],
                    )
                )
            )
        return pb.ClusterResponse(labels=list(labels))

    return script


def test_a_busy_engine_is_asked_again_after_its_delay(engine):
    engine.cluster_script = _busy_then(2, (0, 0, 1, 2))

    result = cluster_rows(ROWS, min_raw_cosine=0.75, priority=Priority.BACKFILL, deadline_s=5.0)

    assert result.labels == (0, 0, 1, 2)
    assert len(engine.cluster_calls) == 3


def test_a_busy_engine_fails_after_the_bounded_attempts(engine):
    engine.cluster_script = _busy_then(99, ())

    with pytest.raises(errors.EngineBusyError):
        cluster_rows(ROWS, min_raw_cosine=0.75, priority=Priority.BACKFILL, deadline_s=5.0)
    assert len(engine.cluster_calls) == cluster_mod.BUSY_ATTEMPTS


def test_labels_that_do_not_align_with_the_rows_are_a_failure(engine):
    engine.cluster_script = _labels(0, 1)

    with pytest.raises(ValueError, match="2 labels for 4 rows"):
        cluster_rows(ROWS, min_raw_cosine=0.75, priority=Priority.BACKFILL, deadline_s=5.0)


def test_ragged_rows_are_refused_before_any_call(engine):
    with pytest.raises(ValueError):
        cluster_rows(
            [[1.0, 0.0], [1.0]], min_raw_cosine=0.75, priority=Priority.BACKFILL, deadline_s=5.0
        )
    assert engine.cluster_calls == []
