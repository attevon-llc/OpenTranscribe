"""The Python side of a transcription: the CPU Whisper stage and the engine-result handoff.

Public API:
    Engine             — runs a stage
    EngineConfig       — configuration (wraps TranscriptionConfig)
    JobSpec            — input spec of a CPU job
    JobResult          — final output
    EngineResult       — engine job result -> save stage handoff
"""

from app.transcription.engine.config import EngineConfig
from app.transcription.engine.engine import Engine
from app.transcription.engine.job import EngineResult
from app.transcription.engine.job import JobResult
from app.transcription.engine.job import JobSpec

__all__ = [
    "Engine",
    "EngineConfig",
    "JobSpec",
    "JobResult",
    "EngineResult",
]
