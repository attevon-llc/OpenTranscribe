"""``EngineClient`` against an in-process engine on a real gRPC channel."""

from __future__ import annotations

import pytest

from app.engine_client import client as engine_client
from app.engine_client import errors
from app.engine_client._gen import engine_pb2 as pb
from tests.unit.support._engine_fakes import FakeEngine
from tests.unit.support._engine_fakes import result_event
from tests.unit.support._engine_fakes import serve

pytestmark = pytest.mark.unit


@pytest.fixture
def engine_and_client():
    made = []

    def start(engine: FakeEngine, **kw):
        server, target = serve(engine)
        client = engine_client.EngineClient(
            target, headers=lambda: {"Authorization": "Bearer abc"}, **kw
        )
        made.append((server, client))
        return client

    yield start
    for server, client in made:
        client.close()
        server.stop(0)


def _request():
    return pb.SubmitRequest(job_id="j1", file_ref="f1")


def test_capacity_is_cached_then_read_again_after_its_ttl(engine_and_client):
    now = [0.0]
    engine = FakeEngine()
    client = engine_and_client(engine, clock=lambda: now[0])
    assert "jobs.diarize" in client.capacity()
    client.capacity()
    assert engine.capacity_calls == 1
    now[0] += engine_client.CAPACITY_TTL_S + 1
    client.capacity()
    assert engine.capacity_calls == 2
    client.invalidate()
    client.capacity()
    assert engine.capacity_calls == 3


def test_another_contract_major_is_refused_before_any_dispatch(engine_and_client):
    engine = FakeEngine(major=2)
    client = engine_and_client(engine)
    with pytest.raises(errors.EnginePreconditionError):
        client.submit(_request(), timeout_s=5)
    assert engine.requests == []


def test_submit_sends_the_secret_as_call_metadata_and_streams_events(engine_and_client):
    def script(request, context):
        yield pb.JobEvent(accepted=pb.Accepted())
        yield pb.JobEvent(progress=pb.Progress(stage=pb.PROGRESS_STAGE_TRANSCRIBE, fraction=0.5))
        yield result_event(language="en", audio_duration_s=3.0)

    engine = FakeEngine(script)
    client = engine_and_client(engine)
    events = list(client.submit(_request(), timeout_s=5))
    assert [e.WhichOneof("kind") for e in events] == ["accepted", "progress", "result"]
    assert engine.metadata[0]["authorization"] == "Bearer abc"


def test_a_chunked_result_arrives_as_one_result_event(engine_and_client):
    payload = pb.JobResult(language="fr", audio_duration_s=9.0).SerializeToString()
    half = len(payload) // 2

    def script(request, context):
        yield pb.JobEvent(result_chunk=pb.ResultChunk(seq=0, data=payload[:half]))
        yield pb.JobEvent(result_chunk=pb.ResultChunk(seq=1, last=True, data=payload[half:]))

    client = engine_and_client(FakeEngine(script))
    (event,) = list(client.submit(_request(), timeout_s=5))
    assert event.WhichOneof("kind") == "result" and event.result.language == "fr"


def test_a_job_error_event_raises_the_typed_error(engine_and_client):
    def script(request, context):
        yield pb.JobEvent(accepted=pb.Accepted())
        yield pb.JobEvent(
            error=pb.JobError(
                code=pb.ERROR_CODE_RESOURCE_EXHAUSTED,
                retry_after_ms=3000,
                reason=pb.ERROR_REASON_AUDIO_BUDGET,
            )
        )

    client = engine_and_client(FakeEngine(script))
    stream = iter(client.submit(_request(), timeout_s=5))
    next(stream)
    with pytest.raises(errors.EngineBusyError) as err:
        next(stream)
    assert err.value.retry_after_s == 3.0 and err.value.reason == "AUDIO_BUDGET"


def test_a_stream_that_aborts_with_a_status_raises_the_typed_error(engine_and_client):
    import grpc

    def script(request, context):
        context.abort(grpc.StatusCode.UNAVAILABLE, "draining")
        yield  # pragma: no cover

    client = engine_and_client(FakeEngine(script))
    with pytest.raises(errors.EngineUnavailableError):
        list(client.submit(_request(), timeout_s=5))


def test_cancel_and_forget_are_unary_calls(engine_and_client):
    engine = FakeEngine()
    client = engine_and_client(engine)
    assert client.cancel("j1") is True and engine.cancelled == ["j1"]
    assert client.erase_file_state("f1").results_dropped == 1 and engine.forgotten == ["f1"]


def test_a_probe_refused_by_a_restarting_engine_is_sent_again_within_its_deadline(
    engine_and_client,
):
    """``Media.Probe`` reads a header and changes nothing, so gRPC's own retry policy resends it."""
    import grpc

    refusals = [grpc.StatusCode.UNAVAILABLE, grpc.StatusCode.RESOURCE_EXHAUSTED]

    def probe(request, context):
        if refusals:
            context.abort(refusals.pop(0), "restarting")
        return pb.ProbeResponse(format_name="matroska,webm")

    engine = FakeEngine()
    engine.features.append("media.probe")
    engine.probe_script = probe
    client = engine_and_client(engine)

    reply = client.media_probe(pb.ProbeRequest(), timeout_s=10)

    assert reply.format_name == "matroska,webm"
    assert len(engine.probe_requests) == 3


def test_a_probe_the_engine_rejects_is_not_sent_again(engine_and_client):
    import grpc

    def probe(request, context):
        context.abort(grpc.StatusCode.INVALID_ARGUMENT, "not media")

    engine = FakeEngine()
    engine.features.append("media.probe")
    engine.probe_script = probe
    client = engine_and_client(engine)

    with pytest.raises(errors.EngineError):
        client.media_probe(pb.ProbeRequest(), timeout_s=10)
    assert len(engine.probe_requests) == 1


def test_a_failed_forget_is_a_typed_error(engine_and_client):
    import grpc

    engine = FakeEngine()
    engine.forget_error = grpc.StatusCode.UNAVAILABLE
    client = engine_and_client(engine)
    with pytest.raises(errors.EngineUnavailableError):
        client.erase_file_state("f1")


def test_holdings_is_one_read_only_call_for_a_batch_of_files(engine_and_client):
    engine = FakeEngine()
    engine.holdings_reply = pb.HoldingsResponse(results_held=2, spool_files_held=1, jobs_running=1)
    client = engine_and_client(engine)
    reply = client.held_file_state(["f1", "f2"])
    assert (reply.results_held, reply.spool_files_held, reply.jobs_running) == (2, 1, 1)
    assert engine.holdings_asked == [["f1", "f2"]] and engine.forgotten == []


def test_a_failed_holdings_call_is_a_typed_error(engine_and_client):
    import grpc

    engine = FakeEngine()
    engine.holdings_error = grpc.StatusCode.UNAVAILABLE
    client = engine_and_client(engine)
    with pytest.raises(errors.EngineUnavailableError):
        client.held_file_state(["f1"])


def test_one_client_per_process_and_target(monkeypatch):
    monkeypatch.setenv("OT_ENGINE_URL", "http://ot-engine:8710")
    monkeypatch.delenv("OT_ENGINE_GRPC_PORT", raising=False)
    first = engine_client.get_client()
    assert engine_client.get_client() is first
    assert engine_client.engine_target() == "ot-engine:8711"
    monkeypatch.setenv("OT_ENGINE_URL", "http://other:8710")
    assert engine_client.get_client() is not first


def test_the_engine_is_registered_only_when_its_secret_is_mounted(monkeypatch):
    monkeypatch.delenv("OT_ENGINE_INTERNAL_SECRET_FILE", raising=False)
    assert engine_client.engine_registered() is False
    monkeypatch.setenv("OT_ENGINE_INTERNAL_SECRET_FILE", "/run/secrets/x")
    assert engine_client.engine_registered() is True
