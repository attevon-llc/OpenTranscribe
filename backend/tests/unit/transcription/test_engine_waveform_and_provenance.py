"""The engine's waveform and provenance reach the stores the Python path writes."""

from __future__ import annotations

import pytest

from app.core import stage_records
from app.engine_client import mapping
from app.engine_client._gen import engine_pb2 as pb
from app.services.files.file_provenance import transcription_facts
from app.services.transcription import pipeline_stage_record_service as stage_service
from app.tasks.transcription import core
from app.tasks.transcription import engine_save
from app.tasks.transcription import engine_task
from app.tasks.transcription import waveform_peaks
from tests.unit.support._plan_contexts import plan_context

pytestmark = pytest.mark.unit


def _peaks(small: int = 500, medium: int = 1000, large: int = 2000) -> dict:
    return {
        name: {
            "data": [i % 256 for i in range(n)],
            "samples": n,
            "duration": 12.5,
            "sample_rate": 22050,
        }
        for name, n in (("small", small), ("medium", medium), ("large", large))
    }


def test_the_engine_peaks_become_the_stored_waveform_shape():
    stored = waveform_peaks.stored_waveform_from_peaks(_peaks())
    assert stored is not None
    assert set(stored) == {"waveform_500", "waveform_1000", "waveform_2000"}
    entry = stored["waveform_500"]
    assert set(entry) == {"data", "samples", "duration", "sample_rate"}
    assert entry["samples"] == len(entry["data"]) == 500
    assert entry["duration"] == 12.5 and entry["sample_rate"] == 22050


def test_a_resolution_of_the_wrong_length_is_not_stored_and_none_means_no_waveform():
    stored = waveform_peaks.stored_waveform_from_peaks(_peaks(small=499))
    assert stored is not None and "waveform_500" not in stored
    assert waveform_peaks.stored_waveform_from_peaks({}) is None
    assert waveform_peaks.stored_waveform_from_peaks(_peaks(499, 999, 1999)) is None


def _payload(waveform):
    result = pb.JobResult(
        language="en",
        audio_duration_s=4.0,
        assigned_segments=[
            pb.AssignedSegment(
                text=" hi",
                start_s=0,
                end_s=1,
                speaker="SPEAKER_00",
                words=[
                    pb.AssignedWord(
                        word=" hi", start_s=0, end_s=1, probability=0.9, speaker="SPEAKER_00"
                    )
                ],
            )
        ],
        provenance=pb.Provenance(
            asr_provider="ot-engine/native", asr_model="whisper-large-v3-turbo"
        ),
    )
    raw = mapping.job_result_to_engine_result(result, task_id="t1")
    return {
        "task_id": "t1",
        "file_id": 1,
        "file_uuid": "f",
        "pipeline_plan": plan_context("local_gpu"),
        "engine_result": raw.serialize(),
        "engine_provenance": {
            "asr_provider": "ot-engine/native",
            "asr_model": "whisper-large-v3-turbo",
        },
        "engine_waveform": waveform,
    }


@pytest.fixture
def save_seams(monkeypatch):
    seen: dict = {"waveforms": [], "fallbacks": []}
    monkeypatch.setattr(
        core, "_validate_and_save_stage_result", lambda *a, **k: {"status": "success"}
    )
    monkeypatch.setattr(
        engine_save, "save_waveform_data", lambda fid, data: seen["waveforms"].append((fid, data))
    )
    monkeypatch.setattr(
        engine_save,
        "_dispatch_waveform_fallback",
        lambda ctx: seen["fallbacks"].append(ctx.file_id),
    )
    return seen


def test_the_waveform_is_stored_once_through_the_existing_writer(save_seams):
    ctx = type("C", (), {"file_id": 1, "file_uuid": "f", "task_id": "t1"})()
    engine_save._save_engine_transcript(ctx, _payload(_peaks()))
    assert [fid for fid, _ in save_seams["waveforms"]] == [1]
    assert set(save_seams["waveforms"][0][1]) == {"waveform_500", "waveform_1000", "waveform_2000"}
    assert save_seams["fallbacks"] == []


def test_a_file_that_already_has_a_waveform_is_not_asked_for_one(save_seams):
    ctx = type("C", (), {"file_id": 1, "file_uuid": "f", "task_id": "t1"})()
    engine_save._save_engine_transcript(ctx, _payload(None))
    assert save_seams["waveforms"] == [] and save_seams["fallbacks"] == []


def test_peaks_the_engine_could_not_give_fall_back_to_the_python_waveform_task(save_seams):
    ctx = type("C", (), {"file_id": 1, "file_uuid": "f", "task_id": "t1"})()
    engine_save._save_engine_transcript(ctx, _payload({}))
    assert save_seams["waveforms"] == [] and save_seams["fallbacks"] == [1]


def test_a_failed_save_stores_no_waveform(save_seams, monkeypatch):
    monkeypatch.setattr(
        core, "_validate_and_save_stage_result", lambda *a, **k: {"status": "error"}
    )
    ctx = type("C", (), {"file_id": 1, "file_uuid": "f", "task_id": "t1"})()
    engine_save._save_engine_transcript(ctx, _payload(_peaks()))
    assert save_seams["waveforms"] == []


def test_the_engine_result_carries_the_waveform_in_the_payload_only_when_asked():
    result = pb.JobResult(
        waveform={
            "small": pb.WaveformResolution(
                data=[1, 2, 3], samples=3, duration=1.5, sample_rate=22050
            )
        }
    )
    out = engine_task._waveform(result)
    assert out == {
        "small": {"data": [1, 2, 3], "samples": 3, "duration": 1.5, "sample_rate": 22050}
    }


def test_the_routing_reason_reaches_the_saved_result(monkeypatch):
    seen: dict = {}

    def capture(ctx, result, payload, diarization_off, *rest):
        seen.update(result)
        return {"status": "error"}

    monkeypatch.setattr(core, "_validate_and_save_stage_result", capture)
    payload = _payload(None)
    payload["engine_provenance"] = {
        "asr_provider": "ot-engine/scriptrs",
        "asr_model": "parakeet-tdt-0_6b-v3@r",
        "asr_routing_reason": "auto_speed",
    }
    ctx = type("C", (), {"file_id": 1, "file_uuid": "f", "task_id": "t1"})()
    engine_save._save_engine_transcript(ctx, payload)
    assert (seen["asr_provider"], seen["asr_model"], seen["asr_routing"]) == (
        "ot-engine/scriptrs",
        "parakeet-tdt-0_6b-v3@r",
        "auto_speed",
    )


def test_an_engine_run_is_recorded_as_a_local_word_timed_transcription():
    facts = transcription_facts("ot-engine/native", "whisper-large-v3-turbo")
    assert facts == {
        "provider": "ot-engine/native",
        "model": "whisper-large-v3-turbo",
        "where": "server",
        "engine": "local",
        "timing": "word",
    }


def test_the_engine_build_and_math_ride_the_asr_stage_record(monkeypatch):
    provenance = {
        "asr_provider": "ot-engine/native",
        "kernel_tier": "sm86",
        "engine_version": "0.8.0",
        "segmentation_math": "fp32",
        "asr_routing_reason": "language_id:de",
    }
    timings = {
        "seconds": {"decode": 1.0, "asr": 8.0, "diarization": 5.0},
        "transfer": {},
        "decode": {},
    }
    records = stage_service.engine_stage_records(
        timings, 120.0, started_at=1.0, engine_version="0.8.0", provenance=provenance
    )
    by_stage = {r.stage: r for r in records}
    assert (by_stage["asr"].extra or {})["provenance"] == provenance
    assert all("provenance" not in (r.extra or {}) for s, r in by_stage.items() if s != "asr")
    assert by_stage["decode"].source == "engine" and by_stage["asr"].audio_seconds == 120.0

    pushed: list = []
    monkeypatch.setattr(stage_records, "push", lambda task_id, recs: pushed.append((task_id, recs)))
    stage_service.record_engine_timings("t1", timings, 120.0, started_at=1.0, provenance=provenance)
    assert pushed and pushed[0][0] == "t1"


@pytest.mark.parametrize(
    ("task", "stored"),
    [
        (pb.ASR_TASK_TRANSCRIBE, "transcribe"),
        (pb.ASR_TASK_TRANSLATE, "translate"),
    ],
)
def test_the_task_the_engine_ran_is_echoed_into_the_provenance(task, stored):
    result = pb.JobResult(provenance=pb.Provenance(asr_provider="ot-engine/native", asr_task=task))
    assert engine_task._provenance(result)["asr_task"] == stored


def test_a_result_that_ran_no_recognition_carries_no_task():
    assert "asr_task" not in engine_task._provenance(pb.JobResult(provenance=pb.Provenance()))


def test_the_saved_result_carries_the_task_the_engine_ran(save_seams, monkeypatch):
    seen: dict = {}

    def _save(ctx, result, payload, diarization_off):
        seen.update(result)
        return {"status": "success"}

    monkeypatch.setattr(core, "_validate_and_save_stage_result", _save)
    ctx = type("C", (), {"file_id": 1, "file_uuid": "f", "task_id": "t1"})()
    payload = _payload(None)
    payload["engine_provenance"]["asr_task"] = "translate"
    engine_save._save_engine_transcript(ctx, payload)
    assert seen["asr_task"] == "translate"


def _translate_inputs(model, translate=True):
    from app.engine_client.request_builder import EngineJobInputs

    return EngineJobInputs(
        job_id="j",
        file_ref="f",
        owner_uuid="o",
        bucket="b",
        key="k",
        snapshot={"translate_to_english": translate},
        family="whisper",
        model=model,
    )


def test_a_translation_that_fell_back_is_recorded_as_the_routing_reason():
    facts = {
        "asr_provider": "ot-engine/native",
        "asr_task": "transcribe",
        "asr_routing_reason": "user_choice",
    }
    out = engine_task._note_translate_fallback(facts, _translate_inputs("whisper-large-v3-turbo"))
    assert out["asr_routing_reason"] == "translate_unsupported"
    assert facts["asr_routing_reason"] == "user_choice"


def test_a_translation_that_ran_adds_no_note():
    facts = {"asr_task": "translate", "asr_routing_reason": "user_choice"}
    assert (
        engine_task._note_translate_fallback(facts, _translate_inputs("whisper-large-v3")) == facts
    )


def test_a_transcription_nobody_asked_to_translate_adds_no_note():
    facts = {"asr_task": "transcribe", "asr_routing_reason": "user_choice"}
    inputs = _translate_inputs("whisper-large-v3-turbo", translate=False)
    assert engine_task._note_translate_fallback(facts, inputs) == facts


def test_a_reroute_reason_is_not_overwritten_by_the_note():
    facts = {"asr_task": "transcribe", "asr_routing_reason": "lid_unsupported_language"}
    out = engine_task._note_translate_fallback(facts, _translate_inputs("whisper-large-v3-turbo"))
    assert out == facts


def test_alignment_and_window_rule_the_engine_reports_reach_the_provenance():
    result = pb.JobResult(
        provenance=pb.Provenance(
            asr_provider="ot-engine/native",
            word_timing="ctc-align:org/m@r",
            embed_window_rule="tile_to_10s",
        )
    )
    facts = engine_task._provenance(result)
    assert (facts["word_timing"], facts["embed_window_rule"]) == (
        "ctc-align:org/m@r",
        "tile_to_10s",
    )
    assert "word_timing" not in engine_task._provenance(pb.JobResult(provenance=pb.Provenance()))


def test_the_saved_result_carries_alignment_and_window_rule(save_seams, monkeypatch):
    seen: dict = {}
    monkeypatch.setattr(
        core,
        "_validate_and_save_stage_result",
        lambda ctx, result, payload, off: seen.update(result) or {"status": "error"},
    )
    ctx = type("C", (), {"file_id": 1, "file_uuid": "f", "task_id": "t1"})()
    payload = _payload(None)
    payload["engine_provenance"]["word_timing"] = "ctc-align:org/m@r"
    payload["engine_provenance"]["embed_window_rule"] = "native_length"
    engine_save._save_engine_transcript(ctx, payload)
    assert (seen["word_timing"], seen["embed_window_rule"]) == (
        "ctc-align:org/m@r",
        "native_length",
    )


def test_the_engines_run_warnings_reach_the_provenance():
    result = pb.JobResult(
        provenance=pb.Provenance(
            asr_provider="ot-engine/native",
            asr_warnings=["vocabulary_not_applied", "language_forced:fr"],
        )
    )
    assert engine_task._provenance(result)["asr_warnings"] == (
        "vocabulary_not_applied,language_forced:fr"
    )
    assert "asr_warnings" not in engine_task._provenance(pb.JobResult(provenance=pb.Provenance()))


def test_the_saved_result_carries_the_warnings_as_a_list(save_seams, monkeypatch):
    seen: dict = {}
    monkeypatch.setattr(
        core,
        "_validate_and_save_stage_result",
        lambda ctx, result, payload, off: seen.update(result) or {"status": "error"},
    )
    ctx = type("C", (), {"file_id": 1, "file_uuid": "f", "task_id": "t1"})()
    payload = _payload(None)
    payload["engine_provenance"]["asr_warnings"] = "vocabulary_not_applied,language_forced:fr"
    engine_save._save_engine_transcript(ctx, payload)
    assert seen["asr_warnings"] == ["vocabulary_not_applied", "language_forced:fr"]


#: ``Provenance`` fields the stored provenance does not carry, each with the reason. A new proto
#: field must be mapped in ``engine_task._provenance`` or listed here, never dropped silently.
_PROVENANCE_NOT_STORED = {
    "diarization_provider": "recorded from the job plan, which names the speaker engine",
    "diarization_model": "recorded from the job plan, which names the speaker model",
}


def test_every_provenance_field_the_engine_returns_is_stored_or_declared_unstored():
    fields = pb.Provenance.DESCRIPTOR.fields
    provenance = pb.Provenance()
    for f in fields:
        if f.name in _PROVENANCE_NOT_STORED:
            continue
        if f.name == "asr_warnings":
            provenance.asr_warnings.append("vocabulary_not_applied")
        else:
            setattr(provenance, f.name, pb.ASR_TASK_TRANSCRIBE if f.name == "asr_task" else "x")
    stored = engine_task._provenance(pb.JobResult(provenance=provenance))
    dropped = [
        f.name for f in fields if f.name not in _PROVENANCE_NOT_STORED and not stored.get(f.name)
    ]
    assert dropped == []
    assert set(_PROVENANCE_NOT_STORED) <= {f.name for f in fields}
