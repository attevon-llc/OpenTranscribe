"""``engine_client.embed``: the one ``Embed`` call (Wave E §1.3). No engine: a fake transport."""

from __future__ import annotations

import grpc
import pytest
from google.protobuf import any_pb2
from google.protobuf import duration_pb2
from google.rpc import error_details_pb2
from google.rpc import status_pb2

from app.engine_client import embed as embed_mod
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.embed import EmbedCallError
from app.engine_client.embed import EmbedItem
from app.engine_client.embed import Priority
from app.engine_client.embed import embed_items

pytestmark = pytest.mark.unit

_REV = "avencera/speakrs-models@67f963b6a1d94fcd4678948237b3cc8bd69bf1d8"


def _reply(*vectors: pb.EmbedVector) -> pb.EmbedReply:
    return pb.EmbedReply(
        vectors=list(vectors),
        provenance=pb.Provenance(
            diarization_provider="ot-engine/speakrs",
            diarization_model=_REV,
            engine_version="0.8.0",
            embedding_math="fp32",
        ),
    )


def test_one_request_per_file_with_one_item_per_speaker_and_the_backfill_class():
    seen: list[tuple[pb.EmbedRequest, float]] = []

    def transport(request, deadline_s):
        seen.append((request, deadline_s))
        return _reply(
            pb.EmbedVector(item_id="a", vector=[0.6, 0.8], quality=0.7, windows_used=2),
            pb.EmbedVector(item_id="b", skipped=pb.SKIP_REASON_TOO_SHORT),
        )

    results, fp = embed_items(
        bucket="media",
        key="u/1/file.wav",
        audio_stream_index=2,
        items=[EmbedItem("a", ((0.0, 3.0), (5.0, 9.5))), EmbedItem("b", ((1.0, 1.2),))],
        priority=Priority.BACKFILL,
        job_id="vpu:run:file:rev",
        deadline_s=120.0,
        transport=transport,
    )
    ((request, deadline),) = seen
    assert deadline == 120.0
    assert request.source.s3.bucket == "media" and request.source.s3.key == "u/1/file.wav"
    assert request.audio_stream_index == 2 and request.priority == pb.PRIORITY_BACKFILL
    assert [(i.item_id, [(w.start_s, w.end_s) for w in i.windows]) for i in request.items] == [
        ("a", [(0.0, 3.0), (5.0, 9.5)]),
        ("b", [(1.0, 1.2)]),
    ]
    ok, skipped = results
    assert ok.status == "ok" and ok.vector == pytest.approx((0.6, 0.8))
    assert ok.quality == pytest.approx(0.7) and ok.windows_used == 2
    assert skipped.status == "insufficient_speech" and skipped.vector is None
    assert fp.model_revision == _REV and fp.math == "fp32" and fp.engine_version == "0.8.0"


def test_an_item_the_engine_did_not_answer_is_a_decode_error_not_a_vector():
    results, _ = embed_items(
        bucket="m",
        key="k",
        audio_stream_index=None,
        items=[EmbedItem("missing", ((0.0, 2.0),))],
        priority=Priority.INTERACTIVE,
        job_id="j",
        deadline_s=5.0,
        transport=lambda request, deadline: _reply(),
    )
    assert results[0].status == "decode_error" and results[0].vector is None


def test_a_single_window_has_no_quality_figure():
    results, _ = embed_items(
        bucket="m",
        key="k",
        audio_stream_index=None,
        items=[EmbedItem("a", ((0.0, 2.0),))],
        priority=Priority.BACKFILL,
        job_id="j",
        deadline_s=5.0,
        transport=lambda r, d: _reply(pb.EmbedVector(item_id="a", vector=[1.0], windows_used=1)),
    )
    assert results[0].status == "ok" and results[0].quality is None


class _FailedCall(grpc.RpcError, grpc.Call):
    def __init__(self, code: grpc.StatusCode, retry_s: int | None):
        self._code = code
        detail = None
        if retry_s is not None:
            info = error_details_pb2.RetryInfo(retry_delay=duration_pb2.Duration(seconds=retry_s))
            packed = any_pb2.Any()
            packed.Pack(info)
            detail = status_pb2.Status(code=code.value[0], message="busy", details=[packed])
        self._status = detail

    def code(self):
        return self._code

    def details(self):
        return "busy"

    def trailing_metadata(self):
        if self._status is None:
            return ()
        return (("grpc-status-details-bin", self._status.SerializeToString()),)

    def initial_metadata(self):
        return ()

    def is_active(self):
        return False

    def time_remaining(self):
        return None

    def cancel(self):
        return False

    def add_callback(self, callback):
        return False


def test_a_refusal_carries_the_engines_retry_delay():
    err = embed_mod._call_error(_FailedCall(grpc.StatusCode.RESOURCE_EXHAUSTED, 7))
    assert isinstance(err, EmbedCallError)
    assert err.status == "RESOURCE_EXHAUSTED" and err.retry_after_s == pytest.approx(7.0)


def test_a_failure_without_details_still_names_its_status():
    err = embed_mod._call_error(_FailedCall(grpc.StatusCode.UNAVAILABLE, None))
    assert err.status == "UNAVAILABLE" and err.retry_after_s is None


@pytest.mark.parametrize("values", [[1.0, 1.0], [0.0, 0.0], [float("nan"), 1.0]])
def test_a_vector_that_is_not_unit_length_fails_its_item(values):
    results, _ = embed_items(
        bucket="m",
        key="k",
        audio_stream_index=None,
        items=[EmbedItem("a", ((0.0, 2.0),))],
        priority=Priority.BACKFILL,
        job_id="j",
        deadline_s=5.0,
        transport=lambda r, d: _reply(pb.EmbedVector(item_id="a", vector=values, windows_used=1)),
    )
    assert results[0].status == "decode_error" and results[0].vector is None
