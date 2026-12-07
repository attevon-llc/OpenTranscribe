"""Python's part of transcription: configuration and the finalize stage.

Transcription (GPU or CPU) and speaker detection run in ``ot-engine``; see ``engine/``.

Usage:
    from app.transcription import Engine, EngineConfig, TranscriptionConfig
"""

from app.transcription.config import TranscriptionConfig
from app.transcription.engine import Engine
from app.transcription.engine import EngineConfig
from app.transcription.engine import JobResult
from app.transcription.engine import RawInferenceResult

__all__ = [
    "TranscriptionConfig",
    "Engine",
    "EngineConfig",
    "JobResult",
    "RawInferenceResult",
]
