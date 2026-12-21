"""What ``engine_job`` does with each typed engine failure (plan section 4.3)."""

from __future__ import annotations

import pytest

from app.core.constants.engine_roles import ENGINE_BUSY_JITTER_S
from app.engine_client import errors
from app.tasks.transcription import engine_task
from app.tasks.transcription.context import TranscriptionContext

pytestmark = pytest.mark.unit


class _RetryError(Exception):
    pass


class _Task:
    def __init__(self, retries: int = 0) -> None:
        self.request = type("R", (), {"retries": retries})()
        self.retried: list[float] = []

    def retry(self, *, exc, countdown, max_retries):
        self.retried.append(countdown)
        return _RetryError()


class _RequeuedError(Exception):
    pass


@pytest.fixture
def ctx():
    return TranscriptionContext("t1", 1, "f1", 2, "p", "n", "audio/mpeg")


@pytest.fixture
def seams(monkeypatch):
    seen: dict = {"failures": [], "requeues": 0, "interrupted": 0}

    def failure(c, task_id, message, kind):
        seen["failures"].append(message)
        return {"status": "error"}

    def requeue(file_uuid, exc, *, stage):
        seen["requeues"] += 1
        raise _RequeuedError

    monkeypatch.setattr(engine_task, "_handle_transcription_failure", failure)
    monkeypatch.setattr(engine_task, "requeue_after_abort", requeue)
    monkeypatch.setattr(engine_task, "_first_deadline", lambda _t: seen.setdefault("first", True))
    import app.services.transcription.transcription_retry as tr

    monkeypatch.setattr(tr, "allow_infra_requeue", lambda _u: (seen.get("allowed", True), 1))
    monkeypatch.setattr(tr, "fail_interrupted_run", lambda _t: seen.update(interrupted=1))
    return seen


def test_a_busy_engine_is_retried_after_its_delay_plus_jitter_and_is_not_a_failure(ctx, seams):
    task = _Task()
    exc = errors.engine_error_for("RESOURCE_EXHAUSTED", "AUDIO_BUDGET", "full", 4000)
    with pytest.raises(_RetryError):
        engine_task._on_engine_error(task, ctx, exc)
    assert 4.0 <= task.retried[0] <= 4.0 + ENGINE_BUSY_JITTER_S
    assert seams["failures"] == []


def test_a_busy_engine_past_the_retry_cap_goes_through_the_retry_policy(ctx, seams):
    task = _Task(retries=10**6)
    with pytest.raises(errors.EngineBusyError):
        engine_task._on_engine_error(task, ctx, errors.engine_error_for("RESOURCE_EXHAUSTED"))
    assert task.retried == [] and len(seams["failures"]) == 1


def test_an_unavailable_engine_requeues_the_stage_without_failing_the_file(ctx, seams):
    with pytest.raises(_RequeuedError):
        engine_task._on_engine_error(_Task(), ctx, errors.engine_error_for("UNAVAILABLE"))
    assert seams["failures"] == []


def test_an_unavailable_engine_past_the_infrastructure_budget_fails_the_run(ctx, seams):
    seams["allowed"] = False
    with pytest.raises(errors.EngineUnavailableError):
        engine_task._on_engine_error(_Task(), ctx, errors.engine_error_for("UNAVAILABLE"))
    assert seams["interrupted"] == 1 and seams["requeues"] == 0


def test_unusable_media_fails_the_file_with_the_fixed_sentence(ctx, seams):
    exc = errors.engine_error_for("INVALID_ARGUMENT", "NO_AUDIO_TRACK", "ffmpeg: /scratch/x")
    assert isinstance(exc, errors.EngineMediaError)
    with pytest.raises(errors.EngineMediaError):
        engine_task._on_engine_error(_Task(), ctx, exc)
    assert seams["failures"] == [exc.user_message]
    assert "/scratch" not in seams["failures"][0]


def test_a_deadline_is_retried_once_then_goes_through_the_policy(ctx, seams, monkeypatch):
    task = _Task()
    with pytest.raises(_RetryError):
        engine_task._on_engine_error(task, ctx, errors.engine_error_for("DEADLINE_EXCEEDED"))
    monkeypatch.setattr(engine_task, "_first_deadline", lambda _t: False)  # the second one
    with pytest.raises(errors.EngineDeadlineError):
        engine_task._on_engine_error(_Task(), ctx, errors.engine_error_for("DEADLINE_EXCEEDED"))
    assert len(seams["failures"]) == 1


def test_a_precondition_failure_never_marks_the_file(ctx, seams, caplog):
    task = _Task()
    with pytest.raises(_RetryError), caplog.at_level("ERROR"):
        engine_task._on_engine_error(task, ctx, errors.engine_error_for("FAILED_PRECONDITION"))
    assert seams["failures"] == []
    assert any("OPERATOR ALERT" in r.message for r in caplog.records)


def test_a_model_no_vram_budget_can_hold_fails_the_file_without_a_retry(ctx, seams, caplog):
    task = _Task()
    exc = errors.engine_error_for(
        "FAILED_PRECONDITION", "EXCEEDS_VRAM_BUDGET", "it needs 3167 MiB of VRAM"
    )
    assert isinstance(exc, errors.EngineCapacityError)
    with pytest.raises(errors.EngineCapacityError), caplog.at_level("ERROR"):
        engine_task._on_engine_error(task, ctx, exc)
    assert task.retried == []
    assert seams["failures"] == [exc.user_message]
    assert not any("OPERATOR ALERT" in r.message for r in caplog.records)


def test_a_model_the_engine_does_not_serve_fails_the_file_without_a_retry(ctx, seams, caplog):
    task = _Task()
    exc = errors.engine_error_for("FAILED_PRECONDITION", "MODEL_NOT_SERVED", "not served")
    assert isinstance(exc, errors.EngineModelNotServedError)
    with pytest.raises(errors.EngineModelNotServedError), caplog.at_level("ERROR"):
        engine_task._on_engine_error(task, ctx, exc)
    assert task.retried == []
    assert seams["failures"] == [exc.user_message]
    assert not any("OPERATOR ALERT" in r.message for r in caplog.records)


def test_an_internal_error_spends_the_retry_budget(ctx, seams):
    with pytest.raises(errors.EngineInternalError):
        engine_task._on_engine_error(
            _Task(), ctx, errors.engine_error_for("INTERNAL", message="panic")
        )
    assert len(seams["failures"]) == 1


def test_a_busy_answer_with_a_tiny_hint_backs_off_as_the_refusal_lasts(ctx, seams):
    """A 50 ms ``retry_after`` once made every queued file resubmit every few seconds."""
    from app.core.constants.engine_roles import ENGINE_BUSY_RETRY_CAP_S

    hint = errors.engine_error_for("RESOURCE_EXHAUSTED", "NO_ROOM", "full", 50)
    waits = []
    for retries in range(12):
        task = _Task(retries=retries)
        with pytest.raises(_RetryError):
            engine_task._on_engine_error(task, ctx, hint)
        waits.append(task.retried[0])
    floors = [2.0, 4.0, 8.0, 16.0, 32.0, 64.0]
    for wait, floor in zip(waits, floors, strict=False):
        assert wait >= floor
    assert waits[-1] >= ENGINE_BUSY_RETRY_CAP_S - 1e-9
    assert max(waits) <= ENGINE_BUSY_RETRY_CAP_S
    assert seams["failures"] == []


def test_the_engines_longer_hint_still_wins_over_the_backoff(ctx, seams):
    task = _Task(retries=0)
    exc = errors.engine_error_for("RESOURCE_EXHAUSTED", "NO_ROOM", "full", 60_000)
    with pytest.raises(_RetryError):
        engine_task._on_engine_error(task, ctx, exc)
    assert task.retried[0] >= 60.0


def test_the_engines_out_of_device_memory_answer_is_retried_later_not_requeued(ctx, seams):
    """The engine answers a unit that ran out of device memory as RESOURCE_EXHAUSTED (it used to
    be UNAVAILABLE, whose small infrastructure budget failed two Parakeet files in 0.5 s)."""
    from app.engine_client._gen import engine_pb2 as pb

    event = pb.JobError(
        code=pb.ERROR_CODE_RESOURCE_EXHAUSTED,
        reason=pb.ERROR_REASON_DEVICE_BYTES,
        message="resource exhausted (device bytes); retry after 5s",
        retry_after_ms=5000,
    )
    exc = errors.error_from_job_error(event)
    assert isinstance(exc, errors.EngineBusyError)
    assert exc.outcome is errors.Outcome.RETRY_LATER

    task = _Task(retries=0)
    with pytest.raises(_RetryError):
        engine_task._on_engine_error(task, ctx, exc)
    assert task.retried[0] >= 5.0
    assert seams["failures"] == []
