"""An engine result finalizes and saves through the GPU path's own functions, reading no audio."""

from __future__ import annotations

import pytest

from app.engine_client import mapping
from app.engine_client._gen import engine_pb2 as pb
from app.tasks.transcription import engine_save
from app.tasks.transcription import pipelines
from app.transcription.engine.config import EngineConfig
from tests.unit._plan_contexts import plan_context

pytestmark = pytest.mark.unit


def _result() -> pb.JobResult:
    return pb.JobResult(
        language="en",
        audio_duration_s=4.0,
        segments=[
            pb.Segment(
                text=" hello there",
                start_s=0.0,
                end_s=2.0,
                words=[
                    pb.Word(word=" hello", start_s=0.0, end_s=0.9, probability=0.9),
                    pb.Word(word=" there", start_s=1.0, end_s=2.0, probability=0.9),
                ],
            )
        ],
        diarize_records=[pb.DiarizeRecord(start_s=0.0, end_s=2.5, speaker="SPEAKER_00")],
    )


def _raw():
    return mapping.job_result_to_raw_inference(
        _result(), task_id="t1", config_snapshot=EngineConfig().to_snapshot()
    )


def test_the_engine_result_has_no_audio_path_and_finalizes_without_the_file_system(monkeypatch):
    raw = _raw()
    assert raw.audio_path == ""

    def no_fs(*_a, **_k):
        raise AssertionError("finalize must not read or write audio")

    monkeypatch.setattr("builtins.open", no_fs)
    monkeypatch.setattr("scipy.io.wavfile.read", no_fs, raising=False)
    out = pipelines.finalize_raw_inference(raw, 1, default_asr_model=None)
    assert out["segments"][0]["speaker"] == "SPEAKER_00"
    assert out["language"] == "en"


def test_the_gpu_path_uses_the_same_finalize(monkeypatch):
    calls: list = []

    def finalize(raw, file_id, **_kw):
        calls.append(raw)
        return {"x": 1}

    monkeypatch.setattr(pipelines, "finalize_raw_inference", finalize)

    class _Engine:
        def __init__(self, config):
            pass

        def run_gpu_stage(self, pre, progress_callback=None):
            return "raw"

    monkeypatch.setattr("app.transcription.Engine", _Engine)
    monkeypatch.setattr(
        pipelines,
        "_build_stage_overrides",
        lambda *_a: {"source_language": "auto", "translate_to_english": False},
    )
    monkeypatch.setattr(pipelines, "_build_engine_config", lambda _o: EngineConfig())
    monkeypatch.setattr(pipelines, "_begin_transcribe_stage", lambda *_a: (None, lambda *a: None))
    ctx = type("C", (), {"file_id": 7})()
    assert pipelines._run_engine_pipeline(ctx, "/w.wav", {}) == {"x": 1}
    assert calls == ["raw"]


def test_engine_save_hands_the_finalized_result_to_the_one_save_function(monkeypatch):
    from app.tasks.transcription import core

    seen: dict = {}

    def fake_save(ctx, result, preprocess_context, diarization_off, shared_wav_path=""):
        seen.update(
            result=result, off=diarization_off, wav=shared_wav_path, context=preprocess_context
        )
        return {"status": "success"}

    monkeypatch.setattr(core, "_validate_and_save_stage_result", fake_save)
    payload = {
        "task_id": "t1",
        "file_id": 1,
        "pipeline_plan": plan_context("local_gpu", "off"),
        "engine_result": _raw().serialize(),
        "engine_provenance": {
            "asr_provider": "ot-engine/ct2",
            "asr_model": "whisper-large-v3-turbo",
        },
    }
    ctx = type("C", (), {"file_id": 1})()
    assert engine_save._finalize_and_save(ctx, payload) == {"status": "success"}
    assert seen["result"]["asr_provider"] == "ot-engine/ct2"
    assert seen["result"]["asr_model"] == "whisper-large-v3-turbo"
    assert seen["off"] is True and seen["wav"] == ""
    assert seen["context"] is payload
