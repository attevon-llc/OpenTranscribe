"""Engine: the lightweight CPU Whisper task Python still runs end to end.

GPU transcription, speaker detection and the assembly of the transcript run in ``ot-engine``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.transcription.engine.job import JobResult
    from app.transcription.engine.job import JobSpec

from app.transcription.engine.config import EngineConfig

logger = logging.getLogger(__name__)


class Engine:
    """Runs a stage with one EngineConfig; stateless, all per-task state is in the dataclasses."""

    def __init__(self, config: EngineConfig) -> None:
        self.config = config

    def process(
        self,
        job: JobSpec,
        progress_callback: Callable[[float, str], None] | None = None,
    ) -> JobResult:
        """Transcribe ``job.audio_path`` on the CPU with the wrapped TranscriptionConfig.

        Args:
            job: Input spec (audio_path, task_id, …).
            progress_callback: Optional (progress, message) callback compatible with the
                Celery task callback signature.

        Returns:
            JobResult with segments (every word on ``SPEAKER_00``) and language.
        """
        from app.transcription.engine.progress import adapt_legacy
        from app.transcription.engine.stages import _CpuStage

        return _CpuStage().run(job, self.config, adapt_legacy(progress_callback))
