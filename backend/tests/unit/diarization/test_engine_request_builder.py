"""``build_job_request``: every snapshot option lands in its field, nothing identifying leaves."""

from __future__ import annotations

from typing import Any

import pytest
from fixtures.engine_object_source import PresignCalls

from app.engine_client import contract
from app.engine_client import request_builder as rb
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.errors import EngineFeatureMissingError
from app.services.diarization.boundary_resolver import BoundarySmoothingConfig

pytestmark = pytest.mark.unit

OWNER = "0f8fad5b-d9cb-469f-a165-70867728950e"
FEATURES = frozenset(
    {
        "jobs.asr",
        "jobs.assembly",
        "jobs.assembly.assigned",
        "jobs.diarize",
        "result.waveform",
        "jobs.gender",
    }
)

SNAPSHOT = {
    "source_language": "de",
    "translate_to_english": False,
    "beam_size": 7,
    "vocabulary": ["Kubernetes", "OpenTranscribe"],
    "vad_threshold": 0.42,
    "vad_min_silence_ms": 1500,
    "vad_min_speech_ms": 200,
    "vad_speech_pad_ms": 300,
    "hallucination_silence_threshold": 2.0,
    "repetition_penalty": 1.1,
    "enable_diarization": True,
    "enable_native_embeddings": True,
    "request_gender": True,
    "enable_overlap_detection": True,
    "overlap_min_duration": 0.3,
    "boundary_acoustic_recheck_enabled": True,
    "boundary_acoustic_cosine_margin": 0.07,
    "boundary_acoustic_max_word_dur": 0.9,
}


def _inputs(**over):
    base: dict[str, Any] = {
        "job_id": "3f2b8a14-6c1e-4d7a-9b0e-1a2b3c4d5e6f",
        "file_ref": "c9b1d3e2-1111-2222-3333-444455556666",
        "owner_uuid": OWNER,
        "bucket": "media",
        "key": "user_7/file_9.mp3",
        "snapshot": SNAPSHOT,
        "family": "whisper",
        "model": "whisper-large-v3-turbo",
        "audio_stream_index": 1,
        "declared_duration_s": 3600.0,
        "return_waveform": True,
    }
    base.update(over)
    return rb.EngineJobInputs(**base)


def _build(inputs=None, features=FEATURES):
    return rb.build_job_request(inputs or _inputs(), secret="s3cret", engine_features=features)


def test_every_snapshot_option_lands_in_its_field():
    req = _build()
    assert req.source.presigned_url == PresignCalls.url("media", "user_7/file_9.mp3")
    assert req.audio_stream_index == 1 and req.declared_duration_s == 3600.0
    assert req.return_waveform is True
    asr = req.asr
    assert asr.family == pb.ASR_FAMILY_WHISPER and asr.model == "whisper-large-v3-turbo"
    assert asr.language == "de" and asr.task == pb.ASR_TASK_TRANSCRIBE and asr.beam == 7
    assert list(asr.hotwords) == ["Kubernetes", "OpenTranscribe"]
    assert asr.word_timestamps is True
    assert asr.hallucination_silence_threshold == 2.0 and asr.repetition_penalty == 1.1
    vad = asr.vad
    assert (vad.enabled, vad.onset) == (True, pytest.approx(0.42))
    assert (vad.min_silence_ms, vad.min_speech_ms, vad.speech_pad_ms) == (1500, 200, 300)
    diar = req.diarization
    assert diar.enabled and diar.return_centroids and diar.request_gender and diar.detect_overlap
    assert diar.overlap_min_duration_s == pytest.approx(0.3)
    assert req.assembly.mode == pb.ASSEMBLY_MODE_ASSIGNED
    boundary = req.assembly.boundary
    assert boundary.acoustic_recheck_enabled is True
    assert boundary.acoustic_cosine_margin == pytest.approx(0.07)
    assert boundary.acoustic_max_word_dur_s == pytest.approx(0.9)


def test_the_assembly_options_carry_the_dedup_smoothing_and_filler_settings():
    smoothing = BoundarySmoothingConfig(
        enabled=False,
        max_island_words=4,
        max_island_duration=2.5,
        min_flank_words=5,
        min_silent_gap=0.6,
        margin_threshold=0.2,
    )
    req = _build(
        _inputs(snapshot={**SNAPSHOT, "enable_dedup": False}, smoothing=smoothing),
    )
    assembly = req.assembly
    assert assembly.deduplicate is False and assembly.HasField("deduplicate")
    assert (assembly.smoothing.enabled, assembly.smoothing.max_island_words) == (False, 4)
    assert assembly.smoothing.max_island_duration_s == pytest.approx(2.5)
    assert assembly.smoothing.min_flank_words == 5
    assert assembly.smoothing.min_silent_gap_s == pytest.approx(0.6)
    assert assembly.smoothing.margin_threshold == pytest.approx(0.2)
    assert assembly.drop_fillers is True


def test_verbatim_keeps_the_hesitation_sounds():
    assert _build(_inputs(verbatim_fillers=True)).assembly.drop_fillers is False


def test_the_defaults_of_the_python_smoother_are_what_an_unconfigured_job_sends():
    smoothing = _build().assembly.smoothing
    defaults = BoundarySmoothingConfig()
    assert smoothing.enabled == defaults.enabled
    assert smoothing.max_island_words == defaults.max_island_words
    assert smoothing.margin_threshold == defaults.margin_threshold
    assert _build().assembly.deduplicate is True


def test_the_diarization_request_has_no_speaker_count_field():
    """Diarization detects any number of speakers itself; nothing on the wire can cap or fix it."""
    names = {f.name for f in pb.DiarizationOptions.DESCRIPTOR.fields}
    assert names.isdisjoint({"min_speakers", "max_speakers", "num_speakers"})


TRANSLATE = {**SNAPSHOT, "source_language": "auto", "translate_to_english": True}


def test_auto_language_is_empty_and_translation_is_the_translate_task():
    req = _build(_inputs(snapshot=TRANSLATE, model="whisper-large-v3"))
    assert req.asr.language == "" and req.asr.task == pb.ASR_TASK_TRANSLATE


@pytest.mark.parametrize(
    "model",
    [
        "whisper-large-v3-turbo",  # the default model
        "whisper-medium.en",
        "whisper-distil-large-v3",
    ],
)
def test_translation_on_a_model_that_cannot_translate_falls_back_to_transcribe(model):
    inputs = _inputs(snapshot=TRANSLATE, model=model)
    assert not rb.translation_available(inputs)
    assert _build(inputs).asr.task == pb.ASR_TASK_TRANSCRIBE


ROUTED = FEATURES | {"jobs.asr.whisper_model"}


@pytest.mark.parametrize(
    ("whisper_model", "expected"),
    [
        ("whisper-large-v3", pb.ASR_TASK_TRANSLATE),  # the chosen Whisper translates
        ("whisper-large-v3-turbo", pb.ASR_TASK_TRANSCRIBE),  # it cannot: the engine would refuse
        ("", pb.ASR_TASK_TRANSLATE),  # none named: the engine judges its slot (family.rs row 2)
    ],
)
def test_a_routed_job_names_its_whisper_and_judges_translation_by_it(whisper_model, expected):
    inputs = _inputs(snapshot=TRANSLATE, family="auto", model="", whisper_model=whisper_model)
    request = _build(inputs, features=ROUTED)
    assert request.asr.whisper_model == whisper_model and request.asr.model == ""
    assert request.asr.task == expected
    assert rb.translation_available(inputs) == (expected == pb.ASR_TASK_TRANSLATE)


def test_the_routed_whisper_needs_its_feature_so_an_older_engine_cannot_ignore_it():
    inputs = _inputs(family="auto", model="", whisper_model="whisper-small")
    assert "jobs.asr.whisper_model" in _build(inputs, features=ROUTED).required_features
    with pytest.raises(EngineFeatureMissingError, match="jobs.asr.whisper_model"):
        _build(inputs)
    # A job that names its model sends no routed Whisper and needs no feature for it.
    assert "jobs.asr.whisper_model" not in _build().required_features


CHOICE = FEATURES | {"jobs.asr.deployment_choice"}


def test_a_job_on_the_deployments_choice_says_so_to_an_engine_that_reads_it():
    """The engine keeps the deployment's chosen model loaded; an engine without the feature is
    not told (the field is advisory, so it never refuses the job), and a per-file model never."""
    chosen = _inputs(deployment_choice=True)
    request = _build(chosen, features=CHOICE)
    assert request.asr.deployment_choice is True
    assert "jobs.asr.deployment_choice" in request.required_features
    assert _build(chosen).asr.deployment_choice is False
    assert _build(_inputs(), features=CHOICE).asr.deployment_choice is False


def test_an_unknown_model_is_left_for_the_engine_to_judge():
    inputs = _inputs(snapshot=TRANSLATE, model="whisper-from-the-future")
    assert rb.translation_available(inputs)
    assert _build(inputs).asr.task == pb.ASR_TASK_TRANSLATE


def test_a_named_model_fails_instead_of_rerouting():
    assert _build(_inputs(allow_reroute=False)).asr.on_unsupported == pb.ON_UNSUPPORTED_FAIL
    assert _build().asr.on_unsupported == pb.ON_UNSUPPORTED_REROUTE


def test_the_serialised_request_names_neither_the_owner_nor_a_database_id():
    wire = _build().SerializeToString()
    assert OWNER.encode() not in wire
    assert b"user_id" not in wire
    key = rb.fairness_key("s3cret", OWNER)
    assert len(key) == rb.FAIRNESS_KEY_BYTES == 16
    assert key in wire
    assert key == rb.fairness_key("s3cret", OWNER) != rb.fairness_key("other", OWNER)
    assert key != rb.fairness_key("s3cret", "someone-else")


def test_required_features_are_what_the_populated_fields_need():
    req = _build()
    assert list(req.required_features) == contract.required_features(req)
    assert set(req.required_features) == FEATURES


def test_a_feature_the_engine_did_not_advertise_is_never_sent():
    with pytest.raises(EngineFeatureMissingError) as err:
        _build(features=frozenset({"jobs.asr", "jobs.assembly", "jobs.diarize"}))
    assert "result.waveform" in str(err.value) and "jobs.gender" in str(err.value)
    assert "jobs.assembly.assigned" in str(err.value)


def test_a_diarization_only_job_asks_for_no_recognition_feature():
    req = _build(
        _inputs(
            family="external",
            model="",
            return_waveform=False,
            snapshot={**SNAPSHOT, "request_gender": False},
        ),
        features=frozenset({"jobs.diarize", "jobs.assembly"}),
    )
    assert req.asr.family == pb.ASR_FAMILY_EXTERNAL
    assert req.assembly.mode == pb.ASSEMBLY_MODE_RAW
    assert not req.HasField("external_transcript")
    assert list(req.required_features) == ["jobs.assembly", "jobs.diarize"]


def test_an_external_transcript_is_carried_with_its_words():
    segments = [
        {
            "text": "hello world",
            "start": 0.0,
            "end": 1.0,
            "words": [
                {"word": "hello", "start": 0.0, "end": 0.4, "score": 0.9},
                {"word": "world", "start": 0.5, "end": 1.0, "probability": 0.8},
            ],
        }
    ]
    req = _build(
        _inputs(
            family="external",
            model="",
            external_segments=segments,
            external_language="en",
            snapshot={**SNAPSHOT, "request_gender": False},
            return_waveform=False,
        ),
        features=frozenset({"jobs.diarize", "jobs.assembly", "jobs.external_transcript"}),
    )
    words = req.external_transcript.segments[0].words
    assert [w.word for w in words] == ["hello", "world"]
    assert [round(w.probability, 1) for w in words] == [0.9, 0.8]
    assert "jobs.external_transcript" in req.required_features


def test_a_staged_scratch_wav_is_the_source_instead_of_the_object():
    """An engine that cannot decode the original reads the 16 kHz WAV preprocess staged on the
    shared scratch volume; without one the object is named by a presigned URL of it."""
    staged = "/scratch/opentranscribe/engine/task-1.wav"
    req = rb.build_job_request(_inputs(scratch_path=staged), secret="s", engine_features=FEATURES)
    assert req.source.WhichOneof("location") == "scratch_path"
    assert req.source.scratch_path == staged
    plain = rb.build_job_request(_inputs(), secret="s", engine_features=FEATURES)
    assert plain.source.WhichOneof("location") == "presigned_url"
    assert plain.source.presigned_url == PresignCalls.url("media", "user_7/file_9.mp3")
    assert not plain.source.HasField("s3")


def test_a_staged_scratch_wav_never_carries_the_original_track_index():
    """U-13: preprocess already extracted track N into the one-stream WAV; asking the engine
    for ``0:a:N`` of that WAV fails every non-first track. The scratch source sends none."""
    staged = "/scratch/opentranscribe/engine/task-2.wav"
    req = rb.build_job_request(
        _inputs(scratch_path=staged, audio_stream_index=2), secret="s", engine_features=FEATURES
    )
    assert req.source.scratch_path == staged
    assert not req.HasField("audio_stream_index")


def test_a_hosted_catalog_is_carried_to_the_engine_and_needs_its_feature():
    """The API enforces the profile itself, and tells the engine so it holds the job to it too."""
    features = FEATURES | {"jobs.catalog_profile"}
    req = rb.build_job_request(_inputs(hosted_catalog=True), secret="s", engine_features=features)
    assert req.catalog_profile == pb.CATALOG_PROFILE_HOSTED
    assert "jobs.catalog_profile" in req.required_features
    with pytest.raises(EngineFeatureMissingError):
        rb.build_job_request(_inputs(hosted_catalog=True), secret="s", engine_features=FEATURES)


def test_a_self_hosted_catalog_leaves_the_engines_own_floor_alone():
    req = _build()
    assert req.catalog_profile == pb.CATALOG_PROFILE_UNSPECIFIED
    assert "jobs.catalog_profile" not in req.required_features
