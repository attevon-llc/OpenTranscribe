"""The Python side of an engine transcription: its configuration and the result handoff.

Transcription (GPU or CPU) and speaker detection run in ``ot-engine``; Python sends the job
and stores the transcript the engine assembled.

Public API:
    EngineConfig       — configuration (wraps TranscriptionConfig)
    JobResult          — final output, in the shape the save path reads
    EngineResult       — engine job result -> save stage handoff
"""

from app.transcription.engine.config import EngineConfig
from app.transcription.engine.job import EngineResult
from app.transcription.engine.job import JobResult

__all__ = [
    "EngineConfig",
    "JobResult",
    "EngineResult",
]
