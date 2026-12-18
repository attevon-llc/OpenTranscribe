"""An engine result saves through the cloud path's own save function, reading no audio."""

from __future__ import annotations

import pytest

from app.engine_client import mapping
from app.engine_client._gen import engine_pb2 as pb
from app.tasks.transcription import engine_save
from tests.unit.support._plan_contexts import plan_context

pytestmark = pytest.mark.unit


def _result() -> pb.JobResult:
    return pb.JobResult(
        language="en",
        audio_duration_s=4.0,
        assigned_segments=[
            pb.AssignedSegment(
                text=" hello there",
                start_s=0.0,
                end_s=2.0,
                speaker="SPEAKER_00",
                words=[
                    pb.AssignedWord(
                        word=" hello", start_s=0.0, end_s=0.9, probability=0.9, speaker="SPEAKER_00"
                    ),
                    pb.AssignedWord(
                        word=" there", start_s=1.0, end_s=2.0, probability=0.9, speaker="SPEAKER_00"
                    ),
                ],
            )
        ],
        diarize_records=[pb.DiarizeRecord(start_s=0.0, end_s=2.5, speaker="SPEAKER_00")],
    )


def _payload() -> dict:
    return {
        "task_id": "t1",
        "file_id": 1,
        "pipeline_plan": plan_context("local_gpu", "off"),
        "engine_result": mapping.job_result_to_engine_result(_result(), task_id="t1").serialize(),
        "engine_provenance": {
            "asr_provider": "ot-engine/native",
            "asr_model": "whisper-large-v3-turbo",
        },
    }


def test_engine_save_hands_the_engine_transcript_to_the_one_save_function(monkeypatch):
    from app.tasks.transcription import core

    seen: dict = {}

    def fake_save(ctx, result, preprocess_context, diarization_off):
        seen.update(result=result, off=diarization_off, context=preprocess_context)
        return {"status": "success"}

    def no_fs(*_a, **_k):
        raise AssertionError("saving the engine's transcript must not read or write audio")

    monkeypatch.setattr(core, "_validate_and_save_stage_result", fake_save)
    monkeypatch.setattr("builtins.open", no_fs)
    ctx = type("C", (), {"file_id": 1})()

    assert engine_save._save_engine_transcript(ctx, _payload()) == {"status": "success"}

    result = seen["result"]
    assert result["asr_provider"] == "ot-engine/native"
    assert result["asr_model"] == "whisper-large-v3-turbo"
    assert result["language"] == "en"
    assert result["segments"][0]["speaker"] == "SPEAKER_00"
    assert [w["speaker"] for w in result["segments"][0]["words"]] == ["SPEAKER_00"] * 2
    assert seen["off"] is True


def test_the_engine_transcript_is_saved_as_final_so_the_boundary_pass_does_not_run_twice(
    monkeypatch,
):
    from app.tasks.transcription import core

    seen: dict = {}
    monkeypatch.setattr(
        core,
        "_validate_and_save_stage_result",
        lambda ctx, result, pre, off: seen.update(result=result) or {"status": "success"},
    )
    engine_save._save_engine_transcript(type("C", (), {"file_id": 1})(), _payload())
    assert seen["result"]["segments_final"] is True
