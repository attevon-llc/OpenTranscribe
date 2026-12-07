"""The Python side of a transcription: an engine job's finalize stage.

Public API:
    Engine             — runs the finalize stage
    EngineConfig       — configuration (wraps TranscriptionConfig)
    JobResult          — final output
    RawInferenceResult — engine job result -> CPU finalize handoff
"""

from app.transcription.engine.config import EngineConfig
from app.transcription.engine.engine import Engine
from app.transcription.engine.job import JobResult
from app.transcription.engine.job import RawInferenceResult

__all__ = [
    "Engine",
    "EngineConfig",
    "JobResult",
    "RawInferenceResult",
]
