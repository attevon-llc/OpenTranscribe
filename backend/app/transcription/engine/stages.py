"""The lightweight CPU Whisper task, start to finish (cpu-transcribe queue)."""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

from app.core.enums import TranscriptionStage

if TYPE_CHECKING:
    from app.transcription.engine.config import EngineConfig
    from app.transcription.engine.job import JobResult
    from app.transcription.engine.job import JobSpec
    from app.transcription.engine.progress import ProgressCallback

logger = logging.getLogger(__name__)


def _single_speaker(transcript: dict) -> dict:
    """Dedup the segments and put every segment and word on ``SPEAKER_00``."""
    from app.transcription.segment_dedup import clean_segments

    transcript["segments"] = clean_segments(transcript["segments"])
    for seg in transcript.get("segments", []):
        seg["speaker"] = "SPEAKER_00"
        for word in seg.get("words", []):
            word["speaker"] = "SPEAKER_00"
    return transcript


class _CpuStage:
    """The lightweight CPU Whisper task: load audio, transcribe, one speaker (a post stage detects)."""

    def run(
        self,
        job: JobSpec,
        config: EngineConfig,
        callback: ProgressCallback | None = None,
    ) -> JobResult:
        """Transcribe one file on the CPU, producing a JobResult."""
        # The ONE cooperative checkpoint (issues #809 shutdown, #823 user cancel); the decode
        # loop in ``transcriber._collect_segments`` checks it per segment.
        from app.core.task_cancellation import stand_down_if_requested
        from app.transcription.audio import load_audio
        from app.transcription.engine.job import JobResult
        from app.transcription.engine.progress import emit
        from app.transcription.transcriber import get_transcriber

        tc = config.transcription_config
        start = time.perf_counter()
        stand_down_if_requested("_CpuStage.run entry")

        # TRANSCRIBE, not PREPARE: the task layer has already announced transcription.
        emit(callback, 0.42, "Loading audio", TranscriptionStage.TRANSCRIBE)
        audio = load_audio(job.audio_path)
        transcriber = get_transcriber(tc)

        emit(callback, 0.43, "Running AI transcription", TranscriptionStage.TRANSCRIBE)
        transcript = transcriber.transcribe(audio, options=tc)
        if not transcript.get("segments"):
            logger.warning("Transcription produced no segments")
            return JobResult(
                segments=[],
                language=transcript.get("language", ""),
                stage_timings={"transcription": time.perf_counter() - start},
            )

        result = _single_speaker(transcript)
        elapsed = time.perf_counter() - start
        logger.info(
            "TIMING: Engine._CpuStage.run TOTAL completed in %.3fs - %d segments, language=%s",
            elapsed,
            len(result.get("segments", [])),
            result.get("language", "unknown"),
        )
        return JobResult(
            segments=result.get("segments", []),
            language=result.get("language", ""),
            stage_timings={"total": elapsed},
        )
