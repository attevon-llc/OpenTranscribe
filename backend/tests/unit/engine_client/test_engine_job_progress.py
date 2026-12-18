"""Engine progress frames: stage mapping, the 0.22 -> 0.6 band, one frame a second, no session."""

from __future__ import annotations

import pytest

from app.core.enums import TranscriptionStage
from app.engine_client import progress as engine_progress
from app.engine_client._gen import engine_pb2 as pb

pytestmark = pytest.mark.unit


class _Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def _throttle(clock=None):
    frames: list[tuple[float, str, TranscriptionStage]] = []
    clock = clock or _Clock()
    throttle = engine_progress.ProgressThrottle(
        lambda p, m, s: frames.append((p, m, s)), clock=clock
    )
    return throttle, frames, clock


def _event(stage: pb.ProgressStage, fraction: float) -> pb.Progress:
    return pb.Progress(stage=stage, fraction=fraction)


@pytest.mark.parametrize(
    ("stage", "expected"),
    [
        (pb.PROGRESS_STAGE_FETCH, TranscriptionStage.PREPARE),
        (pb.PROGRESS_STAGE_DECODE, TranscriptionStage.PREPARE),
        (pb.PROGRESS_STAGE_TRANSCRIBE, TranscriptionStage.TRANSCRIBE),
        (pb.PROGRESS_STAGE_DIARIZE, TranscriptionStage.DIARIZE),
        (pb.PROGRESS_STAGE_ASSEMBLE, TranscriptionStage.FINALIZE),
    ],
)
def test_each_engine_stage_is_filed_under_its_transcription_stage(stage, expected):
    throttle, frames, _ = _throttle()
    assert throttle.on_progress(_event(stage, 0.5)) is True
    assert frames[0][2] is expected


def test_frames_stay_inside_the_band_and_never_move_backwards():
    throttle, frames, clock = _throttle()
    sequence = [
        (pb.PROGRESS_STAGE_FETCH, 0.0),
        (pb.PROGRESS_STAGE_TRANSCRIBE, 0.5),
        (pb.PROGRESS_STAGE_DIARIZE, 0.1),  # diarization runs beside ASR: a lower position
        (pb.PROGRESS_STAGE_TRANSCRIBE, 1.0),
        (pb.PROGRESS_STAGE_ASSEMBLE, 1.0),
    ]
    for stage, fraction in sequence:
        clock.now += 2
        throttle.on_progress(_event(stage, fraction))
    values = [p for p, _, _ in frames]
    assert all(engine_progress.BAND_START <= v <= engine_progress.BAND_END for v in values)
    assert values == sorted(values)
    assert values[-1] == pytest.approx(engine_progress.BAND_END)


def test_at_most_one_frame_per_second_the_latest_event_wins():
    throttle, frames, clock = _throttle()
    emitted = []
    for i in range(50):  # 50 events in 0.5 s
        clock.now += 0.01
        emitted.append(throttle.on_progress(_event(pb.PROGRESS_STAGE_TRANSCRIBE, i / 100)))
    assert emitted.count(True) == 1
    assert len(frames) == 1
    clock.now += 1.0
    assert throttle.on_progress(_event(pb.PROGRESS_STAGE_TRANSCRIBE, 0.9)) is True
    assert len(frames) == 2
    assert frames[1][0] > frames[0][0]


def test_an_unspecified_stage_is_dropped():
    throttle, frames, _ = _throttle()
    assert throttle.on_progress(_event(pb.PROGRESS_STAGE_UNSPECIFIED, 0.5)) is False
    assert frames == []


def test_no_database_session_is_opened_per_frame(monkeypatch):
    from app.db import session_utils

    def boom(*_a, **_k):
        raise AssertionError("progress must not open a database session")

    monkeypatch.setattr(session_utils, "session_scope", boom)
    monkeypatch.setattr(session_utils, "get_refreshed_object", boom)
    throttle, frames, clock = _throttle()
    for i in range(5):
        clock.now += 1.5
        throttle.on_progress(_event(pb.PROGRESS_STAGE_TRANSCRIBE, i / 5))
    assert len(frames) == 5
