"""Engine: the one stage Python still runs around transcription.

``run_cpu_finalize`` is the dedup and speaker assignment of an ``ot-engine`` job's result.
Transcription (GPU or CPU) and speaker detection run in ``ot-engine``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.transcription.engine.job import JobResult
    from app.transcription.engine.job import RawInferenceResult

from app.transcription.engine.config import EngineConfig

logger = logging.getLogger(__name__)


class Engine:
    """Runs a stage with one EngineConfig; stateless, all per-task state is in the dataclasses."""

    def __init__(self, config: EngineConfig) -> None:
        self.config = config

    def run_cpu_finalize(
        self,
        raw: RawInferenceResult,
        progress_callback: Callable[[float, str], None] | None = None,
    ) -> JobResult:
        """Dedup segments and assign speakers to an engine job's result.

        Args:
            raw: RawInferenceResult mapped from the engine's JobResult.
            progress_callback: Optional legacy (float, str) callback.

        Returns:
            JobResult with fully assigned segments and embeddings.
        """
        from app.transcription.engine.progress import adapt_legacy
        from app.transcription.engine.stages import _FinalizeStage

        stage_config = EngineConfig.from_snapshot(raw.config_snapshot)
        return _FinalizeStage().run(raw, stage_config, adapt_legacy(progress_callback))
