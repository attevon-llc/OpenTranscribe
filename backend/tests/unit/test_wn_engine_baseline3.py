"""Baseline-3 through the Rust engine (scripts/wn_oracle/run-baseline3-engine.sh, engine_baseline3.py).

The runner must refuse GPU 0 before it starts an engine, and the comparison with v0.7.0 must
count only words both transcripts contain, at the two start tolerances it reports.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_DIR = _REPO / "scripts" / "wn_oracle"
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
