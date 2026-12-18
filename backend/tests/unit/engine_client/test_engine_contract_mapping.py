"""Engine results map onto ``EngineResult`` field for field.

The golden case rebuilds a real v0.7.0 result (the speakrs trio of the boundary fixture, which is
what the engine replaces) as an engine ``JobResult``, sends it through the wire encoding and maps
it back. Every value is copied, never computed, so floats compare exactly. The trio is the native
one because its centroids are speakrs float32 values, which is what ``Centroid.vector`` carries;
the PyAnnote trio's centroids are float64 and could not round-trip through that field. The
transcript is the one the Python finalize stage assembled from that trio (the
``karpathy_10m_native`` assembly golden), which is what an ``ASSIGNED`` job returns.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from app.core.enums import TranscriptionStage
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.job import EngineResult
from app.engine_client.mapping import PROGRESS_STAGES
from app.engine_client.mapping import ResultAssembler
from app.engine_client.mapping import ResultChunkError
from app.engine_client.mapping import job_result_to_engine_result
from tests.unit.engine_client.engine_assembly_goldens import assigned_wire
from tests.unit.engine_client.engine_assembly_goldens import golden_stage
from tests.unit.engine_client.engine_assembly_goldens import saved_segments

pytestmark = pytest.mark.unit

_FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "boundary"
    / "karpathy_10m_native.rawinfer.json"
)


def _raw() -> dict[str, Any]:
    raw: dict[str, Any] = json.loads(_FIXTURE.read_text())
    return raw


_CASE = "karpathy_10m_native"


def _job_result_from_raw(raw: dict[str, Any]) -> pb.JobResult:
    """What an engine would send for ``raw``: the inverse of the mapper, written independently."""
    result = pb.JobResult(language=raw["language"], audio_duration_s=raw["audio_duration_s"])
    assigned_wire(golden_stage(_CASE), result)
    for rec in raw["diarize_records"]:
        result.diarize_records.add(start_s=rec["start"], end_s=rec["end"], speaker=rec["speaker"])
    overlap = raw["overlap_info"]
    result.overlap.count = overlap["count"]
    result.overlap.duration_s = overlap["duration"]
    for region in overlap["regions"]:
        result.overlap.regions.add(start_s=region["start"], end_s=region["end"])
    for label, vector in raw["native_speaker_embeddings"].items():
        result.centroids.add(label=label, vector=vector)
    result.centroids_normalised = True
    for label, gender in raw["speaker_gender"].items():
        entry = result.speaker_gender[label]
        entry.label = gender["label"]
        entry.confidence = gender["confidence"]
        entry.windows = gender["windows"]
    result.stage_timings.seconds.update(raw["stage_timings"])
    wire = pb.JobResult()
    wire.ParseFromString(result.SerializeToString())
    return wire


def test_golden_result_maps_field_for_field() -> None:
    raw = _raw()
    expected = EngineResult(
        task_id=raw["task_id"],
        audio_duration_s=raw["audio_duration_s"],
        language=raw["language"],
        segments=saved_segments(golden_stage(_CASE)),
        diarize_records=raw["diarize_records"],
        overlap_info=raw["overlap_info"],
        native_speaker_embeddings=raw["native_speaker_embeddings"],
        speaker_gender=raw["speaker_gender"],
        stage_timings=raw["stage_timings"],
        diarization_provider=None,
        diarization_model=None,
    )

    mapped = job_result_to_engine_result(_job_result_from_raw(raw), task_id=raw["task_id"])

    for field in dataclasses.fields(EngineResult):
        assert getattr(mapped, field.name) == getattr(expected, field.name), field.name
    # The fixture must exercise every mapped plane, or the loop above proves little.
    assert expected.segments and expected.diarize_records and expected.speaker_gender
    assert expected.overlap_info["regions"] and expected.native_speaker_embeddings


def test_centroid_with_missing_label_maps_by_label() -> None:
    result = pb.JobResult()
    result.centroids.add(label="SPEAKER_00", vector=[1.0, 0.0])
    result.centroids.add(label="SPEAKER_02", vector=[0.0, 1.0])

    mapped = job_result_to_engine_result(result, task_id="t")

    assert mapped.native_speaker_embeddings == {
        "SPEAKER_00": [1.0, 0.0],
        "SPEAKER_02": [0.0, 1.0],
    }


def test_absent_planes_map_to_the_values_the_pipeline_uses_for_none() -> None:
    mapped = job_result_to_engine_result(pb.JobResult(), task_id="t")

    assert mapped.native_speaker_embeddings is None
    assert mapped.speaker_gender is None
    assert mapped.overlap_info == {}
    assert mapped.diarization_provider is None
    assert mapped.segments == []


def test_provenance_names_the_engine() -> None:
    result = pb.JobResult()
    result.provenance.diarization_provider = "ot-engine/speakrs"
    result.provenance.diarization_model = "rev-abc"

    mapped = job_result_to_engine_result(result, task_id="t")

    assert (mapped.diarization_provider, mapped.diarization_model) == (
        "ot-engine/speakrs",
        "rev-abc",
    )


def test_stage_names_match_wire_enum() -> None:
    # Optimization plan section 4.3: fetch and decode report as prepare, assemble as finalize.
    assert dict(PROGRESS_STAGES) == {
        pb.PROGRESS_STAGE_FETCH: TranscriptionStage.PREPARE,
        pb.PROGRESS_STAGE_DECODE: TranscriptionStage.PREPARE,
        pb.PROGRESS_STAGE_TRANSCRIBE: TranscriptionStage.TRANSCRIBE,
        pb.PROGRESS_STAGE_DIARIZE: TranscriptionStage.DIARIZE,
        pb.PROGRESS_STAGE_ASSEMBLE: TranscriptionStage.FINALIZE,
    }
    sent = {v.number for v in pb.ProgressStage.DESCRIPTOR.values} - {pb.PROGRESS_STAGE_UNSPECIFIED}
    assert set(PROGRESS_STAGES) == sent


def _chunks(data: bytes, cuts: list[int]) -> list[pb.ResultChunk]:
    bounds = [0, *sorted(cuts), len(data)]
    parts = [data[a:b] for a, b in zip(bounds, bounds[1:], strict=False)]
    return [
        pb.ResultChunk(seq=i, last=i == len(parts) - 1, data=part) for i, part in enumerate(parts)
    ]


def _assemble(chunks: list[pb.ResultChunk], max_bytes: int) -> pb.JobResult | None:
    assembler = ResultAssembler(max_bytes=max_bytes)
    out = None
    for chunk in chunks:
        out = assembler.feed(chunk)
    return out


def _irregular_cuts(length: int, step: int) -> list[int]:
    """Cut points whose gaps grow: step, 2*step, 3*step, ... (uneven parts, not one size)."""
    cuts, at, gap = [], 0, step
    while at + gap < length:
        at += gap
        cuts.append(at)
        gap += step
    return cuts


@pytest.mark.parametrize("size", [7, 100, 4096, 65536, 1 << 30])
def test_result_chunks_reassemble_at_fixed_sizes(size: int) -> None:
    expected = _job_result_from_raw(_raw())
    data = expected.SerializeToString()

    out = _assemble(_chunks(data, list(range(size, len(data), size))), max_bytes=len(data))

    # Message equality, not byte equality: protobuf leaves map-field order unspecified on
    # serialisation (JobResult has map fields), so re-serialised bytes can legitimately differ.
    assert out == expected


@pytest.mark.parametrize("step", [1, 13, 997])
def test_result_chunks_reassemble_at_uneven_sizes(step: int) -> None:
    expected = _job_result_from_raw(_raw())
    data = expected.SerializeToString()

    out = _assemble(_chunks(data, _irregular_cuts(len(data), step)), max_bytes=len(data))

    assert out == expected


def test_single_byte_chunks_reassemble() -> None:
    small = pb.JobResult(language="en", audio_duration_s=1.5)
    data = small.SerializeToString()

    out = _assemble(_chunks(data, list(range(1, len(data)))), max_bytes=len(data))

    assert out == small


def _broken(kind: str) -> list[pb.ResultChunk]:
    chunks = _chunks(pb.JobResult(language="en", audio_duration_s=2.0).SerializeToString(), [3, 6])
    if kind == "missing":
        return [chunks[0], chunks[2]]
    if kind == "duplicated":
        return [chunks[0], chunks[1], chunks[1], chunks[2]]
    if kind == "reordered":
        return [chunks[1], chunks[0], chunks[2]]
    return [*chunks, pb.ResultChunk(seq=3, last=True)]  # after the last


@pytest.mark.parametrize("kind", ["missing", "duplicated", "reordered", "after_last"])
def test_broken_chunk_sequences_raise(kind: str) -> None:
    with pytest.raises(ResultChunkError):
        _assemble(_broken(kind), max_bytes=1 << 20)


def test_oversize_total_raises() -> None:
    data = pb.JobResult(language="en" * 50).SerializeToString()

    with pytest.raises(ResultChunkError, match="exceeds"):
        _assemble(_chunks(data, [10]), max_bytes=len(data) - 1)


def test_undecodable_payload_raises_a_chunk_error() -> None:
    with pytest.raises(ResultChunkError):
        _assemble([pb.ResultChunk(seq=0, last=True, data=b"\xff\xff\xff")], max_bytes=64)
