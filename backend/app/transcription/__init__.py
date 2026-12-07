"""Python's part of transcription: configuration and the engine-result handoff.

Transcription (GPU or CPU) and speaker detection run in ``ot-engine``; see ``engine/``.

Usage:
    from app.transcription import EngineConfig, TranscriptionConfig
"""

from app.transcription.config import TranscriptionConfig
from app.transcription.engine import EngineConfig
from app.transcription.engine import EngineResult
from app.transcription.engine import JobResult

__all__ = [
    "TranscriptionConfig",
    "EngineConfig",
    "JobResult",
    "EngineResult",
]
