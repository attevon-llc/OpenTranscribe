"""The Python side of a transcription: the CPU Whisper stage and an engine job's finalize.

Public API:
    Engine             — runs a stage
    EngineConfig       — configuration (wraps TranscriptionConfig)
    JobSpec            — input spec of a CPU job
    JobResult          — final output
    RawInferenceResult — engine job result -> CPU finalize handoff
"""

from app.transcription.engine.config import EngineConfig
from app.transcription.engine.engine import Engine
from app.transcription.engine.job import JobResult
from app.transcription.engine.job import JobSpec
from app.transcription.engine.job import RawInferenceResult

__all__ = [
    "Engine",
    "EngineConfig",
    "JobSpec",
    "JobResult",
    "RawInferenceResult",
]
