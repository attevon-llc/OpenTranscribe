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
    """Counts lease beats and flags any beat that lands after ``closed`` is set.

    ``closed`` is set by the test the moment ``engine_job.run`` returns, so ``late`` answers
    exactly "did the lease beat after the task ended". A beat while the stream is still open is
    legitimate however many there are, which is why the stream stand-in below waits on
    :meth:`at_least` instead of on a time budget.
    """

    def __init__(self) -> None:
        self.count = 0
        self.closed = False
        self.late = threading.Event()
        self._waiters: list[tuple[int, threading.Event]] = []

    def at_least(self, beats: int) -> threading.Event:
        """An event that is set once the lease has been beaten ``beats`` times."""
        reached = threading.Event()
        self._waiters.append((beats, reached))
        if self.count >= beats:
            reached.set()
        return reached

    def __call__(self, *_a, **_k) -> None:
        if self.closed:
            self.late.set()
        self.count += 1
        for beats, reached in self._waiters:
            if self.count >= beats:
                reached.set()


@pytest.fixture
def task_seams(monkeypatch):
    """``engine_job`` with its database, Redis and engine seams replaced by no-ops."""
    beats = _Beats()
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


def _engine_job_context() -> dict:
    return {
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


def _heartbeat_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name.startswith("heartbeat-")]


def test_the_lease_is_beaten_while_the_stream_is_open_and_not_after(task_seams, monkeypatch):
    beats = task_seams
    enough = beats.at_least(4)
    # The stream ends only after four MORE beats: the lease keeps beating for as long as the
    # stream is open, and the beats in that stretch are not "after the stream ended". Under host
    # load the thread that ends the stream can be descheduled this long, which is what made the
    # earlier form of this test (any beat after the fourth fails) flaky.
    still_open = beats.at_least(8)
    beats_while_open: list[int] = []

    def stream_open(ctx, preprocess_context, route, client):
        assert enough.wait(10), "the lease was not beaten while the stream was open"
        assert still_open.wait(10), "the lease stopped beating while the stream was still open"
        beats_while_open.append(beats.count)
        return {"status": "ok"}

    monkeypatch.setattr(engine_task, "run_engine_job", stream_open)
    assert engine_task.engine_job.run(_engine_job_context()) == {"status": "ok"}
    beats.closed = True
    assert beats_while_open[0] >= 8
    assert _heartbeat_threads() == [], "the heartbeat thread outlived the task"
    assert not beats.late.wait(0.3), "the lease kept beating after the stream ended"


def test_a_beat_in_flight_when_the_stream_ends_finishes_before_the_task_returns(
    task_seams, monkeypatch
):
    """The one interleaving that could re-extend a finished job's lease: a beat mid-write.

    The first loop beat blocks inside the Redis write; the stream ends while it is blocked; a
    timer lets the write finish 0.2 s later. The task must not return before that write is done,
    otherwise the beat lands after the lease was released and revives it for a whole TTL.
    """
    in_flight = threading.Event()
    write_released = threading.Event()
    write_done = threading.Event()

    def slow_beat(task_id, started, *, first, owner=None):
        if first:
            return
        in_flight.set()
        write_released.wait(10)
        write_done.set()

    monkeypatch.setattr(task_liveness, "_beat", slow_beat)

    def stream_open(ctx, preprocess_context, route, client):
        assert in_flight.wait(10), "no loop beat started"
        threading.Timer(0.2, write_released.set).start()
        return {"status": "ok"}

    monkeypatch.setattr(engine_task, "run_engine_job", stream_open)
    assert engine_task.engine_job.run(_engine_job_context()) == {"status": "ok"}
    assert write_done.is_set(), "the task returned while a lease beat was still being written"
    assert _heartbeat_threads() == []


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
