"""The client refuses another contract major and never sends a field the engine cannot see.

proto3 drops unknown fields silently (the diar-native ``device`` incident in
``app/transcription/CLAUDE.md``). These tests pin the two checks that close that hole: the major
version from ``AdminService.Capacity``, and ``required_features``, whose field table must cover every
request field (checked by walking the proto's own descriptor) and must only name features the
contract defines (read from ``ot-engine-proto``'s ``FEATURES``).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from google.protobuf.descriptor import Descriptor
from google.protobuf.descriptor import FieldDescriptor

from app.engine_client import contract
from app.engine_client._gen import engine_pb2 as pb

pytestmark = pytest.mark.unit

_PROTO_CRATE_LIB = (
    Path(__file__).resolve().parents[3] / "engine" / "crates" / "ot-engine-proto" / "src" / "lib.rs"
)
_REQUESTS = (
    pb.SubmitRequest.DESCRIPTOR,
    pb.EmbedRequest.DESCRIPTOR,
    pb.ClusterRequest.DESCRIPTOR,
    pb.RedactRequest.DESCRIPTOR,
    pb.AlignRequest.DESCRIPTOR,
    pb.ClassifyRequest.DESCRIPTOR,
    pb.RerankRequest.DESCRIPTOR,
    pb.EmbedTextRequest.DESCRIPTOR,
    pb.NerRequest.DESCRIPTOR,
    pb.DetectPiiRequest.DESCRIPTOR,
    pb.SentencesRequest.DESCRIPTOR,
    pb.StemRequest.DESCRIPTOR,
    pb.StopwordsRequest.DESCRIPTOR,
    pb.WordTokensRequest.DESCRIPTOR,
    pb.ProbeRequest.DESCRIPTOR,
    pb.ThumbnailRequest.DESCRIPTOR,
    pb.RenderRequest.DESCRIPTOR,
    pb.StitchRequest.DESCRIPTOR,
    pb.WaveformRequest.DESCRIPTOR,
)


def _capacity(major: int, minor: int = 0, features: tuple[str, ...] = ()) -> pb.CapacityResponse:
    reply = pb.CapacityResponse(features=list(features))
    reply.contract_version.major = major
    reply.contract_version.minor = minor
    return reply


def _diarize_only() -> pb.SubmitRequest:
    request = pb.SubmitRequest(job_id="j", file_ref="f", priority=pb.PRIORITY_BULK)
    request.source.s3.bucket = "media"
    request.source.s3.key = "k"
    request.asr.family = pb.ASR_FAMILY_EXTERNAL
    request.diarization.enabled = True
    request.diarization.return_centroids = True
    return request


@pytest.mark.parametrize("major", [0, 2])
def test_client_refuses_major_mismatch(major: int) -> None:
    with pytest.raises(contract.ContractMismatchError, match=f"contract {major}"):
        contract.check_capacity(_capacity(major, features=("jobs.diarize",)))


def test_client_refuses_a_reply_without_a_version() -> None:
    with pytest.raises(contract.ContractMismatchError):
        contract.check_capacity(pb.CapacityResponse(features=["jobs.diarize"]))


def test_client_accepts_a_newer_minor_and_returns_its_features() -> None:
    features = contract.check_capacity(_capacity(1, 7, ("jobs.diarize", "embed.windows")))

    assert features == frozenset({"jobs.diarize", "embed.windows"})


def test_diarize_only_request_needs_only_jobs_diarize() -> None:
    assert contract.required_features(_diarize_only()) == ["jobs.diarize"]


def test_feature_gate_blocks_unadvertised_field() -> None:
    request = _diarize_only()
    request.diarization.request_gender = True

    with pytest.raises(contract.FeatureNotAdvertisedError) as caught:
        contract.stamp_required_features(request, frozenset({"jobs.diarize"}))

    assert caught.value.missing == frozenset({"jobs.gender"})
    assert list(request.required_features) == []


def test_stamp_writes_what_the_request_needs() -> None:
    request = _diarize_only()
    request.return_waveform = True

    stamped = contract.stamp_required_features(
        request, frozenset({"jobs.diarize", "result.waveform", "embed.windows"})
    )

    assert stamped == ["jobs.diarize", "result.waveform"]
    assert list(request.required_features) == stamped


def test_asr_family_decides_whether_asr_is_needed() -> None:
    request = _diarize_only()
    request.asr.family = pb.ASR_FAMILY_PARAKEET

    assert contract.required_features(request) == ["jobs.asr", "jobs.diarize"]


def test_embed_request_needs_embed_windows() -> None:
    request = pb.EmbedRequest(samples_f32le=b"\x00" * 8, priority=pb.PRIORITY_BACKFILL)
    request.items.add(item_id="a").windows.add(start_s=0.0, end_s=1.0)

    assert contract.required_features(request) == ["embed.windows"]


def test_cluster_options_need_speakers_cluster_and_the_chunk_carries_them() -> None:
    options = pb.ClusterOptions(dim=256, min_raw_cosine=0.75, priority=pb.PRIORITY_BULK)

    assert contract.required_features(options) == ["speakers.cluster"]
    chunk = pb.ClusterRequest(options=options, ids=[b"a"], vectors_f32le=b"\x00" * 1024)
    assert contract.required_features(chunk) == ["speakers.cluster"]
    assert contract.stamp_required_features(options, frozenset({"speakers.cluster"})) == [
        "speakers.cluster"
    ]
    assert list(options.required_features) == ["speakers.cluster"]


@pytest.mark.parametrize(
    ("request_", "feature"),
    [
        (pb.ClassifyRequest(model_id="m", texts=["a"], priority=pb.PRIORITY_BULK), "text.classify"),
        (pb.RerankRequest(model_id="m", query="q", passages=["p"]), "text.rerank"),
        (pb.EmbedTextRequest(model_id="m", texts=["a"], fairness_key=b"k" * 16), "text.embed"),
        (pb.NerRequest(model_id="m", texts=["a"], labels=["person"], threshold=0.5), "text.ner"),
        (
            pb.DetectPiiRequest(texts=["a"], language="en", use_ner=True, ner_model_id="m"),
            "text.pii",
        ),
        (pb.SentencesRequest(texts=["a"], language="en"), "text.sentences"),
        (pb.StemRequest(language="english", words=["a"]), "text.lexical"),
        (pb.StopwordsRequest(language="english"), "text.lexical"),
        (pb.WordTokensRequest(texts=["a"]), "text.lexical"),
    ],
)
def test_each_text_request_needs_only_its_role(
    request_: contract.EngineRequest, feature: str
) -> None:
    assert contract.required_features(request_) == [feature]


def test_text_role_gate_blocks_an_engine_that_serves_another_role() -> None:
    request = pb.ClassifyRequest(model_id="m", texts=["a"], priority=pb.PRIORITY_INTERACTIVE)

    with pytest.raises(contract.FeatureNotAdvertisedError) as caught:
        contract.stamp_required_features(request, frozenset({"text.embed"}))

    assert caught.value.missing == frozenset({"text.classify"})


def test_unmapped_field_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    table = dict(contract.FIELD_FEATURES)
    del table["ot_engine.v1.SubmitRequest.return_waveform"]
    monkeypatch.setattr(contract, "FIELD_FEATURES", table)
    request = _diarize_only()
    request.return_waveform = True

    with pytest.raises(contract.ContractTableError, match="return_waveform"):
        contract.required_features(request)


def _reachable_fields(roots: tuple[Descriptor, ...]) -> dict[str, FieldDescriptor]:
    seen: dict[str, FieldDescriptor] = {}
    pending = list(roots)
    visited: set[str] = set()
    while pending:
        message = pending.pop()
        if message.full_name in visited:
            continue
        visited.add(message.full_name)
        for field in message.fields:
            seen[field.full_name] = field
            if field.message_type is not None:
                pending.append(field.message_type)
    return seen


def test_required_features_table_is_complete() -> None:
    fields = _reachable_fields(_REQUESTS)
    table = contract.FIELD_FEATURES

    assert set(fields) - set(table) == set(), "request fields without a feature entry"
    assert set(table) - set(fields) == set(), "feature entries for fields that do not exist"
    for name, entry in table.items():
        if isinstance(entry, dict):
            enum_type = fields[name].enum_type
            assert enum_type is not None, f"{name} has a per-value entry but is not an enum"
            assert set(entry) == {v.name for v in enum_type.values}, name


def _contract_features() -> set[str]:
    source = _PROTO_CRATE_LIB.read_text()
    block = re.search(r"pub const FEATURES: &\[&str\] = &\[(.*?)\];", source, re.DOTALL)
    assert block is not None, "FEATURES not found in ot-engine-proto"
    return set(re.findall(r'"([^"]+)"', block.group(1)))


def test_feature_table_uses_contract_vocabulary() -> None:
    named: set[str] = set()
    for entry in contract.FIELD_FEATURES.values():
        values = entry.values() if isinstance(entry, dict) else [entry]
        named |= {v for v in values if v is not None}

    vocabulary = _contract_features()
    assert named, "the table names no feature"
    assert named - vocabulary == set()


def test_the_playback_feature_is_part_of_the_contract_vocabulary() -> None:
    """``playback.v1`` is advertised by the engine, so it must be a name `Features::new` accepts."""
    assert contract.PLAYBACK_FEATURE == "playback.v1"
    assert contract.PLAYBACK_FEATURE in _contract_features()


def test_supported_major_equals_the_rust_contract_version() -> None:
    source = _PROTO_CRATE_LIB.read_text()
    match = re.search(r"CONTRACT_VERSION: \(u32, u32\) = \((\d+), (\d+)\)", source)
    assert match is not None
    assert int(match.group(1)) == contract.SUPPORTED_MAJOR


def test_a_render_needs_the_feature_of_its_kind_not_its_neighbours() -> None:
    wav = pb.RenderRequest(
        source=pb.Source(presigned_url="http://minio/a"), kind=pb.RENDER_KIND_WAV_16K_MONO
    )
    aac = pb.RenderRequest(
        source=pb.Source(presigned_url="http://minio/a"),
        kind=pb.RENDER_KIND_PLAYBACK_AAC,
        bitrate_kbps=128,
    )

    export = pb.RenderRequest(
        source=pb.Source(presigned_url="http://minio/a"),
        kind=pb.RENDER_KIND_AUDIO_EXPORT,
        audio_format=pb.AUDIO_EXPORT_FORMAT_MP3,
    )
    mux = pb.RenderRequest(
        source=pb.Source(presigned_url="http://minio/a"),
        kind=pb.RENDER_KIND_SUBTITLE_MUX,
        subtitle_container=pb.SUBTITLE_CONTAINER_MKV,
        subtitles=b"1\n",
    )

    assert contract.required_features(wav) == ["media.wav"]
    assert contract.required_features(aac) == ["media.rendition"]
    assert contract.required_features(export) == ["media.audio_export"]
    assert contract.required_features(mux) == ["media.subtitle_mux"]


def test_a_flac_export_needs_its_own_feature_so_an_old_engine_refuses_it() -> None:
    """An engine that predates FLAC would read the unknown format as ``original``."""
    flac = pb.RenderRequest(
        source=pb.Source(presigned_url="http://minio/a"),
        kind=pb.RENDER_KIND_AUDIO_EXPORT,
        audio_format=pb.AUDIO_EXPORT_FORMAT_FLAC,
    )

    assert contract.required_features(flac) == ["media.audio_export", "media.audio_export.flac"]


def test_a_stitch_and_a_waveform_each_need_their_own_feature() -> None:
    stitch = pb.StitchRequest(parts=[pb.Source(scratch_path="/scratch/a.mp4")], extension="mp4")
    wave = pb.WaveformRequest(source=pb.Source(scratch_path="/scratch/a.wav"))

    assert contract.required_features(stitch) == ["media.stitch"]
    assert contract.required_features(wave) == ["media.waveform"]
