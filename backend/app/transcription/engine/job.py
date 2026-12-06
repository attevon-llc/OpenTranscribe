"""Job dataclasses: spec, result, and the engine-result handoff.

JobSpec → Engine.process() → JobResult                          (CPU Whisper task)
ot-engine JobResult → RawInferenceResult → run_cpu_finalize() → JobResult (engine path)
"""

from __future__ import annotations

import json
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
    """Final output from Engine.process() / run_cpu_finalize().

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
class RawInferenceResult:
    """Serializable handoff from the engine job to the CPU finalize stage.

    All fields are JSON-safe (numpy arrays converted to lists at boundary).
    Size budget: 0.6–2.5 MB for a 4.7 h file — under Celery/Redis limits.
    """

    task_id: str
    audio_path: str  # for re-loading if needed
    audio_duration_s: float
    language: str
    raw_segments: list[dict]  # Whisper segments before dedup/speaker-assignment
    diarize_records: list[dict]  # {"start", "end", "speaker"} per turn
    overlap_info: dict
    native_speaker_embeddings: dict[str, list[float]] | None  # numpy → list at boundary
    config_snapshot: dict
    stage_timings: dict[str, float] = field(default_factory=dict)
    # Per-speaker gender from the sidecar, classified off the same audio as diarization.
    # None when the engine did not produce it (fork path, or feature disabled).
    speaker_gender: dict | None = None
    # The engine that ACTUALLY served diarization (issue #706) — see JobResult's fields.
    diarization_provider: str | None = None
    diarization_model: str | None = None

    def serialize(self) -> dict:
        emb = None
        if self.native_speaker_embeddings is not None:
            emb = {
                k: v.tolist() if hasattr(v, "tolist") else list(v)
                for k, v in self.native_speaker_embeddings.items()
            }
        return {
            "task_id": self.task_id,
            "audio_path": self.audio_path,
            "audio_duration_s": self.audio_duration_s,
            "language": self.language,
            "raw_segments": self.raw_segments,
            "diarize_records": self.diarize_records,
            "overlap_info": self.overlap_info,
            "native_speaker_embeddings": emb,
            "speaker_gender": self.speaker_gender,
            "config_snapshot": self.config_snapshot,
            "stage_timings": self.stage_timings,
            "diarization_provider": self.diarization_provider,
            "diarization_model": self.diarization_model,
        }

    @classmethod
    def deserialize(cls, payload: dict) -> RawInferenceResult:
        return cls(
            task_id=payload["task_id"],
            audio_path=payload["audio_path"],
            audio_duration_s=payload["audio_duration_s"],
            language=payload["language"],
            raw_segments=payload["raw_segments"],
            diarize_records=payload.get("diarize_records", []),
            overlap_info=payload.get("overlap_info", {}),
            native_speaker_embeddings=payload.get("native_speaker_embeddings"),
            speaker_gender=payload.get("speaker_gender"),
            config_snapshot=payload.get("config_snapshot", {}),
            stage_timings=payload.get("stage_timings", {}),
            diarization_provider=payload.get("diarization_provider"),
            diarization_model=payload.get("diarization_model"),
        )

    @staticmethod
    def _json_size(payload: dict) -> int:
        return len(json.dumps(payload))
