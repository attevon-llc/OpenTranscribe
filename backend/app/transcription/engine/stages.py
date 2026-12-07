"""Engine stage implementation.

``_FinalizeStage`` runs on the cpu queue: dedup and speaker assignment of an ot-engine job's
result.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import numpy as np

from app.core import stage_timing
from app.core.enums import TranscriptionStage

if TYPE_CHECKING:
    from app.transcription.engine.config import EngineConfig
    from app.transcription.engine.job import JobResult
    from app.transcription.engine.job import RawInferenceResult
    from app.transcription.engine.progress import ProgressCallback

logger = logging.getLogger(__name__)


def _single_speaker(transcript: dict) -> dict:
    """Dedup the segments and put every segment and word on ``SPEAKER_00``."""
    from app.utils.segment_dedup import clean_segments

    transcript["segments"] = clean_segments(transcript["segments"])
    for seg in transcript.get("segments", []):
        seg["speaker"] = "SPEAKER_00"
        for word in seg.get("words", []):
            word["speaker"] = "SPEAKER_00"
    return transcript


class _FinalizeStage:
    """Stage 3 (CPU): segment dedup and speaker assignment."""

    def run(
        self,
        raw: RawInferenceResult,
        config: EngineConfig,
        callback: ProgressCallback | None = None,
    ) -> JobResult:
        """Reconstruct diarization result, dedup segments, assign speakers."""

        from app.transcription.diarize_result import DiarizeResult
        from app.transcription.engine.job import JobResult
        from app.transcription.engine.progress import emit

        t0 = time.perf_counter()
        tc = config.transcription_config

        transcript: dict = {"segments": raw.raw_segments, "language": raw.language}

        if raw.diarize_records:
            diarize_df = DiarizeResult(
                start=np.array([r["start"] for r in raw.diarize_records]),
                end=np.array([r["end"] for r in raw.diarize_records]),
                speaker=np.array([r["speaker"] for r in raw.diarize_records]),
            )

            if tc.enable_dedup:
                from app.utils.segment_dedup import clean_segments

                transcript["segments"] = clean_segments(transcript["segments"])

            emit(callback, 0.65, "Assigning speakers to transcript", TranscriptionStage.FINALIZE)
            from app.transcription.speaker_assigner import assign_speakers

            with stage_timing.stage("speaker_assignment"):
                result = assign_speakers(diarize_df, transcript)

            if raw.overlap_info.get("count", 0) > 0:
                result["overlap_info"] = raw.overlap_info
            if raw.native_speaker_embeddings:
                result["native_speaker_embeddings"] = raw.native_speaker_embeddings
            if raw.speaker_gender:
                result["speaker_gender"] = raw.speaker_gender
        else:
            result = _single_speaker(transcript)

        return JobResult(
            segments=result.get("segments", []),
            language=result.get("language", ""),
            overlap_info=result.get("overlap_info", {}),
            native_speaker_embeddings=result.get("native_speaker_embeddings"),
            speaker_gender=result.get("speaker_gender"),
            stage_timings={**raw.stage_timings, "finalize": time.perf_counter() - t0},
            diarization_provider=raw.diarization_provider,
            diarization_model=raw.diarization_model,
        )
