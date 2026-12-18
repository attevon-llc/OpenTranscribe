"""Cancel reaches the engine within one poll; the lease is beaten while the stream is open."""

from __future__ import annotations

import contextlib
import threading
import time

import pytest

from app.core import task_liveness
from app.core.task_cancellation import TranscriptionCancelledError
from app.core.worker_shutdown import TranscriptionAbortedError
from app.engine_client import client as engine_client
from app.engine_client import stream as engine_stream
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.progress import ProgressThrottle
from app.tasks.transcription import engine_task
from app.tasks.transcription.engine_routing import EngineRoute
from tests.unit.support._engine_fakes import FakeEngine
from tests.unit.support._engine_fakes import result_event
from tests.unit.support._engine_fakes import serve
from tests.unit.support._plan_contexts import plan_context

pytestmark = pytest.mark.unit

POLL_S = 0.05


@pytest.fixture
def served():
    made = []

    def start(engine: FakeEngine) -> engine_client.EngineClient:
        server, target = serve(engine)
        client = engine_client.EngineClient(target, headers=dict)
        made.append((server, client))
        return client

    yield start
    for server, client in made:
        client.close()
        server.stop(0)


def _wait_for(event: threading.Event, seconds: float = 5.0) -> None:
    assert event.wait(seconds), "the engine never saw the Cancel"


def _running_job(engine: FakeEngine, *, ends_on_cancel: bool):
    """A job that reports progress, then runs until the engine is told to cancel it."""

    def script(request, context):
        yield pb.JobEvent(accepted=pb.Accepted())
        yield pb.JobEvent(progress=pb.Progress(stage=pb.PROGRESS_STAGE_TRANSCRIBE, fraction=0.1))
        if ends_on_cancel:
            engine.cancel_seen.wait(10)
            yield pb.JobEvent(cancelled=pb.Cancelled())
        else:
            gone = threading.Event()
            context.add_callback(gone.set)
            gone.wait(10)

    engine.script = script


def _consume(client, *, cancelled=lambda _t: False, shutting_down=lambda: False, grace=5.0):
    frames: list = []
    return engine_stream.consume_job(
        client,
        pb.SubmitRequest(job_id="job-1", file_ref="f"),
        task_id="task-1",
        throttle=ProgressThrottle(lambda *a: frames.append(a)),
        timeout_s=30,
        poll_s=POLL_S,
        cancel_grace_s=grace,
        cancelled=cancelled,
        shutting_down=shutting_down,
    )


def test_the_cancel_flag_is_forwarded_as_cancel_within_one_poll(served):
    engine = FakeEngine()
    _running_job(engine, ends_on_cancel=True)
    client = served(engine)
    flag = threading.Event()
    threading.Timer(0.2, flag.set).start()
    started = time.monotonic()
    with pytest.raises(TranscriptionCancelledError):
        _consume(client, cancelled=lambda _t: flag.is_set())
    waited = time.monotonic() - started
    assert engine.cancelled == ["job-1"]
    assert waited < 0.2 + 4 * POLL_S + 0.5, f"cancel took {waited:.2f}s"


def test_an_engine_that_ignores_cancel_is_dropped_after_the_grace_period(served):
    engine = FakeEngine()
    _running_job(engine, ends_on_cancel=False)
    client = served(engine)
    with pytest.raises(TranscriptionCancelledError):
        _consume(client, cancelled=lambda _t: True, grace=0.2)
    assert engine.cancelled == ["job-1"]


def test_a_worker_shutdown_detaches_without_cancelling_the_job(served):
    engine = FakeEngine()
    _running_job(engine, ends_on_cancel=False)
    client = served(engine)
    with pytest.raises(TranscriptionAbortedError):
        _consume(client, shutting_down=lambda: True)
    assert engine.cancelled == []


def test_a_finished_job_returns_its_result_and_stops_the_watcher(served):
    engine = FakeEngine(lambda r, c: iter([result_event(language="en", audio_duration_s=2.0)]))
    client = served(engine)
    result = _consume(client)
    assert result.language == "en"
    assert [t for t in threading.enumerate() if t.name.startswith("engine-watch-")] == []


def test_a_stream_that_ends_without_a_terminal_event_is_an_unavailable_engine(served):
    from app.engine_client.errors import EngineUnavailableError

    client = served(FakeEngine(lambda r, c: iter([pb.JobEvent(accepted=pb.Accepted())])))
    with pytest.raises(EngineUnavailableError):
        _consume(client)


class _Beats:
    """Counts lease beats; ``enough`` is set at ``want`` beats, ``extra`` on any beat after."""

    def __init__(self, want: int) -> None:
        self.count = 0
        self.want = want
        self.enough = threading.Event()
        self.extra = threading.Event()

    def __call__(self, *_a, **_k) -> None:
        self.count += 1
        if self.enough.is_set():
            self.extra.set()
        elif self.count >= self.want:
            self.enough.set()


@pytest.fixture
def task_seams(monkeypatch):
    """``engine_job`` with its database, Redis and engine seams replaced by no-ops."""
    beats = _Beats(want=4)
    monkeypatch.setattr(task_liveness, "_beat", beats)
    monkeypatch.setattr(task_liveness, "_release", lambda *_a: None)
    monkeypatch.setattr(task_liveness, "_hand_back", lambda *_a: None)
    monkeypatch.setattr(
        task_liveness.task_recovery_config, "TRANSCRIPTION_HEARTBEAT_INTERVAL", 0.02
    )
    monkeypatch.setattr(engine_task, "_superseded_or_none", lambda *_a, **_k: None)
    monkeypatch.setattr(engine_task, "session_scope", lambda: contextlib.nullcontext())
    monkeypatch.setattr(engine_task, "update_task_status", lambda *_a, **_k: None)
    monkeypatch.setattr(engine_task, "get_client", lambda: object())
    return beats


def test_the_lease_is_beaten_while_the_stream_is_open_and_not_after(task_seams, monkeypatch):
    beats = task_seams
    beats_while_open: list[int] = []

    def stream_open(ctx, preprocess_context, route, client):
        assert beats.enough.wait(10), "the lease was not beaten while the stream was open"
        beats_while_open.append(beats.count)
        return {"status": "ok"}

    monkeypatch.setattr(engine_task, "run_engine_job", stream_open)
    context = {
        "task_id": "task-1",
        "file_uuid": "f-uuid",
        "file_id": 1,
        "user_id": 2,
        "storage_path": "p",
        "file_name": "n",
        "content_type": "audio/mpeg",
        "pipeline_plan": plan_context("local_gpu"),
        "engine_route": EngineRoute(family="whisper").to_context(),
    }
    assert engine_task.engine_job.run(context) == {"status": "ok"}
    assert beats_while_open[0] >= 4
    assert not beats.extra.wait(0.3), "the lease kept beating after the stream ended"


def test_a_failure_in_this_task_cancels_the_engine_job(served):
    """Anything but a worker shutdown that ends the stream early must not leave the job running.

    The progress callback writes to the DB and the WebSocket; when it raised, the task marked the
    file failed while the engine job kept its GPU lease.
    """
    engine = FakeEngine()
    _running_job(engine, ends_on_cancel=False)
    client = served(engine)

    def broken_sink(*_args: object) -> None:
        raise RuntimeError("progress write failed")

    with pytest.raises(RuntimeError, match="progress write failed"):
        engine_stream.consume_job(
            client,
            pb.SubmitRequest(job_id="job-1", file_ref="f"),
            task_id="task-1",
            throttle=ProgressThrottle(broken_sink),
            timeout_s=30,
            poll_s=POLL_S,
            cancelled=lambda _t: False,
            shutting_down=lambda: False,
        )
    assert engine.cancelled == ["job-1"]


def test_a_finished_job_is_not_cancelled(served):
    engine = FakeEngine(lambda r, c: iter([result_event(language="en", audio_duration_s=2.0)]))
    client = served(engine)
    _consume(client)
    assert engine.cancelled == []
