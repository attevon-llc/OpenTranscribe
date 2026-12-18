"""Speaker detection for a cloud or BYO transcript is a diarization-only job on the engine."""

from __future__ import annotations

from typing import Any

import pytest
from fixtures.engine_object_source import PresignCalls

from app.engine_client import client as engine_client
from app.engine_client._gen import engine_pb2 as pb
from app.services.diarization import engine_provider as provider_module
from app.services.diarization.engine_provider import EngineDiarizationProvider
from app.services.diarization.errors import DiarizerConfigUnusableError
from app.services.diarization.factory import DiarizationProviderFactory
from app.services.diarization.types import DiarizeConfig
from app.services.diarization.types import EngineJobRef
from app.services.engine_roles import engine_switch
from tests.unit.support._engine_fakes import FakeEngine
from tests.unit.support._engine_fakes import serve

pytestmark = pytest.mark.unit

_DB: Any = None

JOB = EngineJobRef(
    job_id="3f2b8a14-6c1e-4d7a-9b0e-1a2b3c4d5e6f",
    file_ref="c9b1d3e2-1111-2222-3333-444455556666",
    owner_uuid="0f8fad5b-d9cb-469f-a165-70867728950e",
    bucket="media",
    key="user_7/file_9.mp3",
    audio_stream_index=2,
    duration_s=61.5,
)


def _script(request, context):
    yield pb.JobEvent(progress=pb.Progress(stage=pb.PROGRESS_STAGE_DIARIZE, fraction=0.5))
    yield pb.JobEvent(
        result=pb.JobResult(
            language="",
            audio_duration_s=61.5,
            diarize_records=[
                pb.DiarizeRecord(start_s=0.0, end_s=4.0, speaker="SPEAKER_00"),
                pb.DiarizeRecord(start_s=4.0, end_s=9.0, speaker="SPEAKER_01"),
            ],
            overlap=pb.Overlap(
                count=1, duration_s=0.5, regions=[pb.TimeSpan(start_s=3.9, end_s=4.4)]
            ),
            centroids=[pb.Centroid(label="SPEAKER_01", vector=[0.1, 0.2, 0.3])],
            provenance=pb.Provenance(
                diarization_provider="ot-engine/speakrs", diarization_model="community-1@abc"
            ),
        )
    )


@pytest.fixture
def engine(monkeypatch):
    fake = FakeEngine(_script)
    server, target = serve(fake)
    client = engine_client.EngineClient(target, headers=dict)
    monkeypatch.setattr(provider_module, "get_client", lambda: client)
    monkeypatch.setattr(provider_module, "engine_secret", lambda: "s3cret")
    yield fake
    client.close()
    server.stop(0)


def test_the_job_is_external_with_no_transcript_and_reads_the_original_by_key(engine):
    EngineDiarizationProvider().diarize("", DiarizeConfig(engine_job=JOB))
    (request,) = engine.requests
    assert request.asr.family == pb.ASR_FAMILY_EXTERNAL
    assert not request.HasField("external_transcript")
    assert request.assembly.mode == pb.ASSEMBLY_MODE_RAW
    assert request.source.presigned_url == PresignCalls.url("media", "user_7/file_9.mp3")
    assert request.job_id == JOB.job_id and request.audio_stream_index == 2
    assert request.diarization.enabled is True
    assert set(request.required_features) == {"jobs.diarize", "jobs.assembly", "jobs.gender"}
    assert JOB.owner_uuid.encode() not in request.SerializeToString()


def test_the_privacy_answers_for_the_file_reach_the_request(engine):
    config = DiarizeConfig(return_centroids=False, request_gender=False, engine_job=JOB)
    EngineDiarizationProvider().diarize("", config)
    diar = engine.requests[0].diarization
    assert diar.return_centroids is False and diar.request_gender is False
    assert "jobs.gender" not in engine.requests[0].required_features


def test_the_result_has_the_shape_the_post_stage_reads(engine):
    frames: list = []
    result = EngineDiarizationProvider().diarize(
        "", DiarizeConfig(engine_job=JOB), lambda p, m: frames.append((p, m))
    )
    assert [(s.start, s.end, s.speaker) for s in result.segments] == [
        (0.0, 4.0, "SPEAKER_00"),
        (4.0, 9.0, "SPEAKER_01"),
    ]
    assert result.num_speakers == 2
    assert (result.provider_name, result.model_name) == ("ot-engine/speakrs", "community-1@abc")
    assert list(result.metadata["diarize_df"].speaker) == ["SPEAKER_00", "SPEAKER_01"]
    assert result.metadata["overlap_info"]["count"] == 1
    assert list(result.metadata["native_embeddings"]) == ["SPEAKER_01"]
    assert result.metadata["native_embeddings"]["SPEAKER_01"].dtype.name == "float32"
    assert frames and frames[0][0] > 0.22


def test_a_call_with_no_file_reference_is_refused_before_any_request(engine):
    from app.engine_client.errors import EnginePreconditionError

    with pytest.raises(EnginePreconditionError):
        EngineDiarizationProvider().diarize("", DiarizeConfig())
    assert engine.requests == []


@pytest.fixture
def families(monkeypatch):
    seen: dict[str, str] = {}
    monkeypatch.setenv("OT_ENGINE_INTERNAL_SECRET_FILE", "/run/secrets/x")
    monkeypatch.setattr(engine_switch, "get_settings_map", lambda db, keys: dict(seen))
    return seen


def test_local_speaker_detection_goes_to_the_engine_once_external_is_enabled(families):
    families.update({"engine.engine_families": "external"})
    provider = DiarizationProviderFactory.create_for_engine("local", 1, _DB)
    assert isinstance(provider, EngineDiarizationProvider)


def test_the_default_serves_every_family_so_local_detection_goes_to_the_engine(families):
    provider = DiarizationProviderFactory.create_for_engine("local", 1, _DB)
    assert isinstance(provider, EngineDiarizationProvider)


@pytest.mark.parametrize("stored", ["whisper", "whisper,parakeet", ""])
def test_a_family_set_without_external_refuses_instead_of_running_elsewhere(families, stored):
    families.update({"engine.engine_families": stored})
    with pytest.raises(DiarizerConfigUnusableError):
        DiarizationProviderFactory.create_for_engine("local", 1, _DB)


def test_a_deployment_with_no_engine_refuses_local_detection(families, monkeypatch):
    monkeypatch.delenv("OT_ENGINE_INTERNAL_SECRET_FILE")
    with pytest.raises(DiarizerConfigUnusableError):
        DiarizationProviderFactory.create_for_engine("local", 1, _DB)


def test_the_post_stage_detects_through_the_engine_without_staging_audio(engine):
    from app.tasks.diarization import rediarize_task

    detection = rediarize_task._detect(
        "local",
        EngineDiarizationProvider(),
        "",
        return_centroids=True,
        request_gender=False,
        engine_job=JOB,
    )
    assert len(detection.frame) == 2
    assert detection.provider == "ot-engine/speakrs"
    assert set(detection.native_embeddings or {}) == {"SPEAKER_01"}
    assert engine.requests[0].diarization.request_gender is False


def test_the_job_reference_names_the_file_and_never_the_owner_id(monkeypatch):
    from app.tasks.diarization import rediarize_task

    meta = {
        "storage_path": "user_7/file_9.mp3",
        "audio_stream_index": 2,
        "duration": 61.5,
        "owner_uuid": JOB.owner_uuid,
    }
    ref = rediarize_task._engine_job_ref(meta, JOB.file_ref, JOB.job_id)
    assert (ref.file_ref, ref.job_id, ref.key) == (JOB.file_ref, JOB.job_id, "user_7/file_9.mp3")
    assert ref.owner_uuid == JOB.owner_uuid and ref.duration_s == 61.5
