"""``engine_client.embed``: the one ``Embed`` call (Wave E §1.3), over the process's one
``EngineClient`` against an in-process engine on a real gRPC channel."""

from __future__ import annotations

import grpc
import pytest
from fixtures.engine_object_source import PresignCalls
from google.protobuf import any_pb2
from google.protobuf import duration_pb2
from google.rpc import error_details_pb2
from google.rpc import status_pb2
from grpc_status import rpc_status

from app.engine_client import client as engine_client
from app.engine_client import embed as embed_mod
from app.engine_client import errors
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.embed import EmbedItem
from app.engine_client.embed import Priority
from app.engine_client.embed import embed_items
from tests.unit.support._engine_fakes import FakeEngine
from tests.unit.support._engine_fakes import serve

pytestmark = pytest.mark.unit

_REV = "avencera/speakrs-models@67f963b6a1d94fcd4678948237b3cc8bd69bf1d8"


@pytest.fixture
def engine(monkeypatch):
    """A fake engine, and ``embed`` wired to one real ``EngineClient`` pointed at it."""
    fake = FakeEngine()
    server, target = serve(fake)
    client = engine_client.EngineClient(target, headers=lambda: {"Authorization": "Bearer abc"})
    monkeypatch.setattr(embed_mod, "get_client", lambda: client)
    yield fake
    client.close()
    server.stop(0)


def _reply(*vectors: pb.EmbedVector) -> pb.EmbedResponse:
    return pb.EmbedResponse(
        vectors=list(vectors),
        provenance=pb.Provenance(
            diarization_provider="ot-engine/speakrs",
            diarization_model=_REV,
            engine_version="0.8.0",
            embedding_math="fp32",
        ),
    )


def _call(items, priority=Priority.BACKFILL, **kw):
    args = {
        "bucket": "m",
        "key": "k",
        "audio_stream_index": None,
        "items": items,
        "priority": priority,
        "job_id": "j",
        "deadline_s": 5.0,
    }
    args.update(kw)
    return embed_items(**args)


def test_one_request_per_file_with_one_item_per_speaker_and_the_backfill_class(engine):
    engine.embed_script = lambda request, context: _reply(
        pb.EmbedVector(item_id="a", vector=[0.6, 0.8], quality=0.7, windows_used=2),
        pb.EmbedVector(item_id="b", skipped=pb.SKIP_REASON_TOO_SHORT),
    )
    results, fp = _call(
        [EmbedItem("a", ((0.0, 3.0), (5.0, 9.5))), EmbedItem("b", ((1.0, 1.2),))],
        bucket="media",
        key="u/1/file.wav",
        audio_stream_index=2,
        job_id="vpu:run:file:rev",
        deadline_s=120.0,
    )
    (request,) = engine.embed_requests
    assert request.source.presigned_url == PresignCalls.url("media", "u/1/file.wav")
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


def test_the_call_carries_the_secret_and_the_stamped_features_over_the_shared_client(engine):
    engine.embed_script = lambda request, context: _reply()
    _call([EmbedItem("a", ((0.0, 2.0),))])
    _call([EmbedItem("a", ((0.0, 2.0),))])
    assert engine.embed_metadata[0]["authorization"] == "Bearer abc"
    assert "embed.windows" in engine.embed_requests[0].required_features
    assert engine.capacity_calls == 1, "the client's cached capacity is reused"


def test_a_feature_the_engine_does_not_serve_is_refused_before_the_call(engine):
    engine.features = [f for f in engine.features if f != "embed.windows"]
    with pytest.raises(errors.EngineFeatureMissingError) as raised:
        _call([EmbedItem("a", ((0.0, 2.0),))])
    assert raised.value.status == "FAILED_PRECONDITION"
    assert engine.embed_requests == []


def test_an_item_the_engine_did_not_answer_is_a_decode_error_not_a_vector(engine):
    engine.embed_script = lambda request, context: _reply()
    results, _ = _call([EmbedItem("missing", ((0.0, 2.0),))], priority=Priority.INTERACTIVE)
    assert results[0].status == "decode_error" and results[0].vector is None


def test_a_single_window_has_no_quality_figure(engine):
    engine.embed_script = lambda r, c: _reply(
        pb.EmbedVector(item_id="a", vector=[1.0], windows_used=1)
    )
    results, _ = _call([EmbedItem("a", ((0.0, 2.0),))])
    assert results[0].status == "ok" and results[0].quality is None


def test_gender_is_requested_only_when_asked_and_comes_back_per_item(engine):
    engine.embed_script = lambda r, c: _reply(
        pb.EmbedVector(
            item_id="a",
            vector=[1.0],
            windows_used=2,
            gender=pb.Gender(label="female", confidence=0.91, windows=2),
        ),
        pb.EmbedVector(item_id="b", vector=[1.0], windows_used=1),
    )
    results, _ = _call(
        [EmbedItem("a", ((0.0, 2.0),)), EmbedItem("b", ((0.0, 2.0),))], request_gender=True
    )
    (request,) = engine.embed_requests
    assert request.request_gender and "embed.gender" in request.required_features
    gender = results[0].gender
    assert gender is not None and (gender.label, gender.windows) == ("female", 2)
    assert gender.confidence == pytest.approx(0.91)
    assert results[1].gender is None, "no verdict for an item the engine could not classify"


def test_a_plain_embed_never_asks_for_gender(engine):
    engine.embed_script = lambda r, c: _reply(pb.EmbedVector(item_id="a", vector=[1.0]))
    results, _ = _call([EmbedItem("a", ((0.0, 2.0),))])
    (request,) = engine.embed_requests
    assert not request.request_gender and "embed.gender" not in request.required_features
    assert results[0].gender is None


def test_gender_against_an_engine_without_the_feature_is_refused_before_the_call(engine):
    engine.features = [f for f in engine.features if f != "embed.gender"]
    with pytest.raises(errors.EngineFeatureMissingError):
        _call([EmbedItem("a", ((0.0, 2.0),))], request_gender=True)
    assert engine.embed_requests == []


def _abort(code: grpc.StatusCode, retry_s: int | None):
    def script(request, context):
        details = []
        if retry_s is not None:
            packed = any_pb2.Any()
            packed.Pack(
                error_details_pb2.RetryInfo(retry_delay=duration_pb2.Duration(seconds=retry_s))
            )
            details.append(packed)
        context.abort_with_status(
            rpc_status.to_status(
                status_pb2.Status(code=code.value[0], message="busy", details=details)
            )
        )

    return script


def test_a_refusal_carries_the_engines_retry_delay(engine):
    engine.embed_script = _abort(grpc.StatusCode.RESOURCE_EXHAUSTED, 7)
    with pytest.raises(errors.EngineBusyError) as raised:
        _call([EmbedItem("a", ((0.0, 2.0),))])
    assert raised.value.status == "RESOURCE_EXHAUSTED"
    assert raised.value.retry_after_s == pytest.approx(7.0)


def test_a_failure_without_details_still_names_its_status(engine):
    engine.embed_script = _abort(grpc.StatusCode.UNAVAILABLE, None)
    with pytest.raises(errors.EngineError) as raised:
        _call([EmbedItem("a", ((0.0, 2.0),))])
    assert raised.value.status == "UNAVAILABLE" and raised.value.retry_after_s is None


@pytest.mark.parametrize("values", [[1.0, 1.0], [0.0, 0.0], [float("nan"), 1.0]])
def test_a_vector_that_is_not_unit_length_fails_its_item(engine, values):
    engine.embed_script = lambda r, c: _reply(
        pb.EmbedVector(item_id="a", vector=values, windows_used=1)
    )
    results, _ = _call([EmbedItem("a", ((0.0, 2.0),))])
    assert results[0].status == "decode_error" and results[0].vector is None
