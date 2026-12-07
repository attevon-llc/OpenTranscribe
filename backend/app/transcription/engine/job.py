"""Job dataclasses: spec, result, and the engine-result handoff.

JobSpec → Engine.process() → JobResult              (CPU Whisper task)
ot-engine JobResult → EngineResult → JobResult      (engine path; the engine assigned the speakers)
"""

from __future__ import annotations

from dataclasses import asdict
from dataclasses import dataclass
from dataclasses import field
from typing import Any


@dataclass
class JobSpec:
    """Input spec for a single transcription job."""

    audio_path: str
    task_id: str
    file_id: int = 0
    user_id: int = 0


@dataclass
class JobResult:
    """Final output of a transcription: ``Engine.process()`` or an ``EngineResult``.

    Shape is a superset of what TranscriptionPipeline.process() returns,
    so to_pipeline_dict() can be used as a drop-in replacement.
    """

    segments: list[dict]
    language: str
    overlap_info: dict = field(default_factory=dict)
    native_speaker_embeddings: dict[str, Any] | None = None
    # Per-speaker gender when the diarization engine produced it (sidecar path).
    speaker_gender: dict | None = None
    stage_timings: dict[str, float] = field(default_factory=dict)
    # The engine that ACTUALLY served diarization for this job (issue #706) — "native" or
    # "pyannote", resolved AFTER any in-process fallback, never the configured backend. None
    # when diarization was disabled/skipped.
    diarization_provider: str | None = None
    diarization_model: str | None = None

    def to_pipeline_dict(self) -> dict:
        """Return the dict shape TranscriptionPipeline.process() returns."""
        result: dict = {
            "segments": self.segments,
            "language": self.language,
        }
        if self.overlap_info.get("count", 0) > 0:
            result["overlap_info"] = self.overlap_info
        if self.native_speaker_embeddings:
            result["native_speaker_embeddings"] = self.native_speaker_embeddings
        if self.speaker_gender:
            result["speaker_gender"] = self.speaker_gender
        if self.diarization_provider:
            result["diarization_provider"] = self.diarization_provider
        if self.diarization_model:
            result["diarization_model"] = self.diarization_model
        return result


@dataclass
class EngineResult:
    """Serializable handoff from the engine job to the save stage.

    The segments are the engine's assigned transcript (``assigned_segments``): cleaned, speakers
    assigned, boundary-smoothed, split at speaker changes and merged, exactly as the save path
    stores them. All fields are JSON-safe, so the payload crosses Celery as plain data.
    """

    task_id: str
    audio_duration_s: float
    language: str
    segments: list[dict]
    diarize_records: list[dict]  # {"start", "end", "speaker"} per turn
    overlap_info: dict
    native_speaker_embeddings: dict[str, list[float]] | None
    stage_timings: dict[str, float] = field(default_factory=dict)
    speaker_gender: dict | None = None
    # The engine that ACTUALLY served diarization (issue #706) — see JobResult's fields.
    diarization_provider: str | None = None
    diarization_model: str | None = None

    def serialize(self) -> dict:
        """The result as plain data."""
        return asdict(self)

    @classmethod
    def deserialize(cls, payload: dict) -> EngineResult:
        """The result a ``serialize`` call wrote."""
        return cls(
            task_id=payload["task_id"],
            audio_duration_s=payload["audio_duration_s"],
            language=payload["language"],
            segments=payload["segments"],
            diarize_records=payload.get("diarize_records", []),
            overlap_info=payload.get("overlap_info", {}),
            native_speaker_embeddings=payload.get("native_speaker_embeddings"),
            speaker_gender=payload.get("speaker_gender"),
            stage_timings=payload.get("stage_timings", {}),
            diarization_provider=payload.get("diarization_provider"),
            diarization_model=payload.get("diarization_model"),
        )

    def to_job_result(self) -> JobResult:
        """The finished transcript in the shape the save path reads."""
        return JobResult(
            segments=self.segments,
            language=self.language,
            overlap_info=self.overlap_info,
            native_speaker_embeddings=self.native_speaker_embeddings,
            speaker_gender=self.speaker_gender,
            stage_timings=self.stage_timings,
            diarization_provider=self.diarization_provider,
            diarization_model=self.diarization_model,
        )
