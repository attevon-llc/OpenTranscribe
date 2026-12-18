"""Baseline-3 through the Rust engine (scripts/bench/wn_oracle/run-baseline3-engine.sh, engine_baseline3.py).

The runner must refuse GPU 0 before it starts an engine, and the comparison with v0.7.0 must
count only words both transcripts contain, at the two start tolerances it reports.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

_REPO = Path(__file__).resolve().parents[3]
_DIR = _REPO / "scripts" / "bench" / "wn_oracle"
_SCRIPT = _DIR / "run-baseline3-engine.sh"
if str(_DIR) not in sys.path:
    sys.path.insert(0, str(_DIR))

import engine_baseline3

_ENV = {
    k: v for k, v in os.environ.items() if k not in {"OT_FORBIDDEN_GPUS", "CUDA_VISIBLE_DEVICES"}
}


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(_SCRIPT), *args],
        capture_output=True,
        text=True,
        env=_ENV,
        timeout=60,
        check=False,
    )


def test_the_runner_documents_itself() -> None:
    done = _run("--help")
    assert done.returncode == 0
    for flag in (
        "--gpu",
        "--engine-bin",
        "--operator-file",
        "--secret-file",
        "--out",
        "--family",
        "--model",
        "--allow-reroute",
    ):
        assert flag in done.stdout


@pytest.mark.parametrize(
    ("family", "reroute", "enum_family", "enum_policy"),
    [
        ("whisper", False, "ASR_FAMILY_WHISPER", "ON_UNSUPPORTED_FAIL"),
        ("parakeet", False, "ASR_FAMILY_PARAKEET", "ON_UNSUPPORTED_FAIL"),
        ("auto", True, "ASR_FAMILY_AUTO", "ON_UNSUPPORTED_REROUTE"),
    ],
)
def test_the_request_asks_for_the_family_and_reroute_policy_given(
    family: str, reroute: bool, enum_family: str, enum_policy: str
) -> None:
    from app.engine_client._gen import engine_pb2 as pb

    request = engine_baseline3._request(
        frozenset({"jobs.asr", "jobs.assembly", "jobs.assembly.assigned", "jobs.diarize"}),
        "/scratch/a.wav",
        family,
        "",
        reroute,
        (),
    )
    assert request.asr.family == getattr(pb, enum_family)
    assert request.asr.on_unsupported == getattr(pb, enum_policy)


@pytest.mark.parametrize("gpu", ["0", "0,1", "x", ""])
def test_the_runner_refuses_gpu_zero_and_junk_before_starting_anything(gpu: str) -> None:
    done = _run("--gpu", gpu, "--engine-bin", "/nonexistent", "--out", "unused")
    assert done.returncode == 2, done.stdout + done.stderr
    assert "refused" in done.stderr or "required" in done.stderr


def _w(text: str, start: float) -> dict[str, object]:
    return {"w": text, "start": start, "end": start + 0.2}


def test_start_agreement_counts_shared_words_at_both_tolerances() -> None:
    ours = [_w(" Hello", 1.00), _w(" there,", 1.50), _w(" extra", 2.0), _w(" world", 3.00)]
    theirs = [_w(" hello", 1.01), _w(" There", 1.62), _w(" world.", 3.30)]
    got = engine_baseline3.start_agreement(ours, theirs)
    assert got["words"] == 3
    assert got["within_20ms"] == pytest.approx(1 / 3)
    assert got["within_100ms"] == pytest.approx(1 / 3)
    near = [_w(" hello", 1.08), _w(" there", 1.55), _w(" world", 3.00)]
    got = engine_baseline3.start_agreement(ours, near)
    assert (got["within_20ms"], got["within_100ms"]) == (pytest.approx(1 / 3), 1.0)


def test_start_agreement_of_nothing_shared_is_zero() -> None:
    got = engine_baseline3.start_agreement([_w(" a", 0.0)], [_w(" b", 0.0)])
    assert got == {"words": 0, "within_20ms": 0.0, "within_100ms": 0.0}


# What `hyp` recorded for the engine at 630d0065f (run r2, benchmark/results/v080/baseline3/
# ln-d-engine-630d0065f-r2/identity.json): solo and concurrent transcripts differed on all three.
_R2 = {
    "ES2004a": {
        "identical": False,
        "text_identical": True,
        "words": 2026,
        "words_moved": 8,
        "max_start_shift_s": 0.04,
    },
    "ES2004a:stage_s": {"asr": 3.39},
    "IS1009a": {
        "identical": False,
        "text_identical": True,
        "words": 1563,
        "words_moved": 1,
        "max_start_shift_s": 0.04,
    },
    "IS1009a:stage_s": {"asr": 2.91},
    "karpathy_full": {
        "identical": False,
        "text_identical": False,
        "words": 14968,
        "words_moved": 6072,
        "max_start_shift_s": 3.02,
    },
    "karpathy_full:stage_s": {"asr": 20.1},
}


def test_the_recorded_r2_identity_fails_on_all_three_recordings() -> None:
    failures = engine_baseline3.identity_failures(_R2)
    assert [f.split(":")[0] for f in failures] == ["ES2004a", "IS1009a", "karpathy_full"]
    assert "6072 of 14968 words moved" in failures[2]
    assert "text differs" in failures[2]
    assert "text differs" not in failures[0]


def test_identical_recordings_pass_and_timings_are_not_recordings() -> None:
    identity = {k: ({**v, "identical": True} if ":" not in k else v) for k, v in _R2.items()}
    assert engine_baseline3.identity_failures(identity) == []


def test_a_recording_without_a_concurrent_result_or_an_empty_run_fails() -> None:
    assert engine_baseline3.identity_failures({"a": None}) == [
        "a: no concurrent transcript to compare"
    ]
    assert engine_baseline3.identity_failures({}) == ["no recording was compared"]


def test_the_hypothesis_reads_the_transcript_the_engine_assembled() -> None:
    """``hyp`` scores what the app stores: the engine's ASSIGNED segments, mapped by the app."""
    from app.engine_client._gen import engine_pb2 as pb

    word = pb.AssignedWord(
        word=" Hi", start_s=1.0, end_s=1.4, probability=0.9, speaker="SPEAKER_01"
    )
    result = pb.JobResult(
        assigned_segments=[
            pb.AssignedSegment(
                text=" Hi", start_s=1.0, end_s=1.4, speaker="SPEAKER_01", words=[word]
            )
        ]
    )
    segments = engine_baseline3._assigned(result, "rec")
    assert segments == [
        {
            "text": " Hi",
            "start": 1.0,
            "end": 1.4,
            "speaker": "SPEAKER_01",
            "words": [
                {
                    "word": " Hi",
                    "start": 1.0,
                    "end": 1.4,
                    "probability": pytest.approx(0.9),
                    "speaker": "SPEAKER_01",
                }
            ],
        }
    ]


def test_the_request_reads_the_staged_file_and_presigns_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _no_presign(*_a: object, **_k: object) -> None:
        raise AssertionError("the runner must not presign an object it never stored")

    monkeypatch.setattr("app.engine_client.request_builder.object_source", _no_presign)
    request = engine_baseline3._request(
        frozenset({"jobs.asr", "jobs.assembly", "jobs.assembly.assigned", "jobs.diarize"}),
        "/scratch/a.wav",
        "whisper",
        "",
        False,
        (),
    )
    assert request.source.HasField("scratch_path")
    assert request.source.scratch_path == "/scratch/a.wav"


def _assigned_result(*words: tuple[str, float, float], speaker: str = "SPEAKER_01"):
    """A JobResult whose transcript is only in ``assigned_segments``, as the chunked engine's is."""
    from app.engine_client._gen import engine_pb2 as pb

    assigned = [
        pb.AssignedWord(word=w, start_s=start, end_s=end, speaker=speaker)
        for w, start, end in words
    ]
    return pb.JobResult(
        assigned_segments=[
            pb.AssignedSegment(
                text="".join(w for w, _, _ in words),
                start_s=words[0][1],
                end_s=words[-1][2],
                speaker=speaker,
                words=assigned,
            )
        ]
    )


def _same_of(a: object, b: object) -> dict[str, Any]:
    same: dict[str, Any] = engine_baseline3._same(
        engine_baseline3._hyp(a, "r"), engine_baseline3._hyp(b, "r")
    )
    return same


def test_two_results_with_the_same_assigned_words_and_turns_are_identical() -> None:
    a = _assigned_result((" Hi", 1.0, 1.4), (" there", 1.5, 1.9))
    got = _same_of(a, _assigned_result((" Hi", 1.0, 1.4), (" there", 1.5, 1.9)))
    assert got["identical"] is True
    assert (got["words"], got["turns"], got["words_moved"]) == (2, 1, 0)


def test_a_word_that_moved_is_not_identical_though_job_result_segments_are_empty() -> None:
    """The old comparison read ``JobResult.segments``, empty on this engine, so it said "identical,
    0 words" for any two results."""
    a = _assigned_result((" Hi", 1.0, 1.4), (" there", 1.5, 1.9))
    b = _assigned_result((" Hi", 1.0, 1.4), (" there", 8.5, 8.9))
    assert not a.segments
    assert not b.segments
    got = _same_of(a, b)
    assert got["identical"] is False
    assert got["text_identical"] is True
    assert got["words"] == 2
    assert got["words_moved"] == 1
    assert got["max_start_shift_s"] == pytest.approx(7.0)


def test_a_changed_word_or_turn_is_not_identical() -> None:
    a = _assigned_result((" Hi", 1.0, 1.4), (" there", 1.5, 1.9))
    text = _same_of(a, _assigned_result((" Hi", 1.0, 1.4), (" where", 1.5, 1.9)))
    assert (text["identical"], text["text_identical"]) == (False, False)
    turns = _same_of(
        a, _assigned_result((" Hi", 1.0, 1.4), (" there", 1.5, 1.9), speaker="SPEAKER_02")
    )
    assert turns["identical"] is False
    assert turns["text_identical"] is True
    assert turns["turns_identical"] is False


def test_a_recording_with_no_words_is_a_failure_not_an_identical_one() -> None:
    from app.engine_client._gen import engine_pb2 as pb

    empty = _same_of(pb.JobResult(), pb.JobResult())
    failures = engine_baseline3.identity_failures({"a": empty})
    assert failures == ["a: the transcript has no words, so nothing was compared"]


class _BusyError(Exception):
    def __init__(self, retry_after_s: float | None) -> None:
        super().__init__("queue_full")
        self.retry_after_s = retry_after_s


def _clock() -> tuple[list[float], object, object]:
    slept: list[float] = []
    now = [0.0]

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds

    return slept, sleep, lambda: now[0]


def test_a_refused_job_is_offered_again_after_the_engines_delay() -> None:
    slept, sleep, now = _clock()
    refusals = [_BusyError(2.5), _BusyError(None), _BusyError(0.5)]

    def attempt() -> str:
        if refusals:
            raise refusals.pop(0)
        return "admitted"

    got = engine_baseline3.admitted(
        attempt, _BusyError, sleep=sleep, now=now, jitter=lambda _w: 0.0
    )
    assert got == "admitted"
    assert slept == [2.5, engine_baseline3.DEFAULT_RETRY_AFTER_S, 0.5]


def test_a_job_the_engine_keeps_refusing_is_raised_when_the_deadline_would_pass() -> None:
    slept, sleep, now = _clock()

    def attempt() -> str:
        raise _BusyError(4.0)

    with pytest.raises(_BusyError):
        engine_baseline3.admitted(
            attempt, _BusyError, give_up_s=10.0, sleep=sleep, now=now, jitter=lambda _w: 0.0
        )
    assert slept == [4.0, 4.0]


def test_an_error_that_is_not_a_refusal_is_not_retried() -> None:
    slept, sleep, now = _clock()

    def attempt() -> str:
        raise ValueError("bad media")

    with pytest.raises(ValueError, match="bad media"):
        engine_baseline3.admitted(attempt, _BusyError, sleep=sleep, now=now)
    assert slept == []


class _FakeEngine:
    """An engine whose queue takes ``capacity`` jobs; it refuses the rest as ``queue_full``."""

    def __init__(self, capacity: int, busy: Callable[..., Exception]) -> None:
        import threading

        self.capacity = capacity
        self.busy = busy
        self.lock = threading.Condition()
        self.attempts = 0
        self.inflight = 0
        self.peak = 0
        self.refused = 0
        self.admitted = 0
        self.recordings = 6

    def capacity_features(self) -> frozenset[str]:
        return frozenset({"jobs.asr", "jobs.assembly", "jobs.assembly.assigned", "jobs.diarize"})

    def submit(self, request: object, timeout_s: float):
        import threading
        from types import SimpleNamespace

        from app.engine_client._gen import engine_pb2 as pb

        with self.lock:
            if threading.current_thread() is not threading.main_thread():
                self.attempts += 1
            self.lock.notify_all()
            if self.inflight >= self.capacity:
                self.refused += 1
                raise self.busy(retry_after_s=0.01)
            self.inflight += 1
            self.admitted += 1
            self.peak = max(self.peak, self.inflight)
        try:
            if threading.current_thread() is not threading.main_thread():
                # The concurrent phase: hold the admitted jobs until every recording has tried
                # once, so the queue really is full when the others arrive.
                with self.lock:
                    self.lock.wait_for(lambda: self.attempts >= self.recordings, timeout=30)
            yield SimpleNamespace(HasField=lambda name: name == "result", result=pb.JobResult())
        finally:
            with self.lock:
                self.inflight -= 1


def test_the_concurrent_phase_waits_for_queue_room_and_still_writes_run_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from app.engine_client import client as client_module
    from app.engine_client.errors import EngineBusyError

    engine = _FakeEngine(capacity=2, busy=EngineBusyError)

    class Client:
        def __init__(self, *_a: object, **_k: object) -> None:
            pass

        def capacity(self) -> frozenset[str]:
            return engine.capacity_features()

        def submit(self, request: object, timeout_s: float):
            return engine.submit(request, timeout_s)

    class NoVram:
        def __init__(self, *_a: object) -> None:
            pass

        def start(self) -> None:
            pass

        def stop(self) -> int:
            return 123

    monkeypatch.setattr(client_module, "EngineClient", Client)
    monkeypatch.setattr(engine_baseline3, "VramPeak", NoVram)
    secret = tmp_path / "secret"
    secret.write_text("s\n")
    out = tmp_path / "out"
    names = [f"rec{i}" for i in range(6)]
    args = engine_baseline3.argparse.Namespace(
        grpc="x",
        secret_file=secret,
        gpu=1,
        engine_pid=1,
        audio=[f"{n}=/scratch/{n}.wav" for n in names],
        family="whisper",
        model="whisper-large-v3-turbo",
        allow_reroute=False,
        out=out,
        align_languages="",
    )
    assert engine_baseline3.cmd_run(args) == 0
    run = json.loads((out / "run.json").read_text())
    assert sorted(run["modes"]["concurrent"]["walls_s"]) == sorted(names)
    assert run["modes"]["concurrent"]["failed"] == {}
    assert run["peak_vram_mib"] == 123
    assert engine.peak <= 2, "more jobs ran than the queue holds"
    assert engine.refused > 0, "the test never hit queue_full"
    assert sorted(p.stem for p in (out / "results" / "concurrent").glob("*.pb")) == sorted(names)
