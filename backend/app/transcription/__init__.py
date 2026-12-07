"""Python's part of transcription: configuration, the CPU Whisper stage, the engine-result handoff.

GPU transcription and speaker detection run in ``ot-engine``; see ``engine/``.

Usage:
    from app.transcription import Engine, EngineConfig, JobSpec, TranscriptionConfig
"""

from app.transcription.config import TranscriptionConfig
from app.transcription.engine import Engine
from app.transcription.engine import EngineConfig
from app.transcription.engine import EngineResult
from app.transcription.engine import JobResult
from app.transcription.engine import JobSpec

__all__ = [
    "TranscriptionConfig",
    "Engine",
    "EngineConfig",
    "JobSpec",
    "JobResult",
    "EngineResult",
]
