"""Engine progress events as notification frames: mapped, banded, rate limited, no database.

The Python path wrote ``Task.progress`` to the database on every emit and held a GPU slot while
doing so. Here a frame is a callback the task supplies (a websocket notification), so this
module never touches a session. Stages of the engine overlap (ASR and diarization run
together), so the position is the furthest any stage has reached, never a sum.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Final

from app.core.enums import TranscriptionStage
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.mapping import PROGRESS_STAGES

#: The share of the whole job's progress bar the engine owns (preprocess ended at 0.20).
BAND_START: Final = 0.22
BAND_END: Final = 0.6
#: At most one frame per this many seconds.
MIN_INTERVAL_S: Final = 1.0

#: ``(start, span)`` of each stage inside the band, as fractions of it.
_WINDOWS: Final[dict[int, tuple[float, float]]] = {
    pb.PROGRESS_STAGE_FETCH: (0.0, 0.05),
    pb.PROGRESS_STAGE_DECODE: (0.05, 0.05),
    pb.PROGRESS_STAGE_TRANSCRIBE: (0.10, 0.60),
    pb.PROGRESS_STAGE_DIARIZE: (0.70, 0.20),
    pb.PROGRESS_STAGE_ASSEMBLE: (0.90, 0.10),
}

_MESSAGES: Final[dict[TranscriptionStage, str]] = {
    TranscriptionStage.PREPARE: "Preparing audio",
    TranscriptionStage.TRANSCRIBE: "Running AI transcription",
    TranscriptionStage.DIARIZE: "Analyzing speaker patterns",
    TranscriptionStage.FINALIZE: "Assembling the transcript",
}

#: ``(progress 0..1, message, stage)``.
FrameSink = Callable[[float, str, TranscriptionStage], None]


class ProgressThrottle:
    """Turns ``Progress`` events into at most one frame per second."""

    def __init__(
        self,
        sink: FrameSink,
        *,
        clock: Callable[[], float] = time.monotonic,
        min_interval_s: float = MIN_INTERVAL_S,
    ) -> None:
        """Create a throttle.

        Args:
            sink: Receives each frame that passes.
            clock: Monotonic seconds; replaceable so a test controls time.
            min_interval_s: Smallest gap between two frames.
        """
        self._sink = sink
        self._clock = clock
        self._min_interval_s = min_interval_s
        self._last_at: float | None = None
        self._position = 0.0

    def on_progress(self, event: pb.Progress) -> bool:
        """Offer one event; ``True`` when a frame was sent.

        An event inside the interval is dropped, not queued: engine progress is lossy by
        contract and the next one carries the newer position.
        """
        window = _WINDOWS.get(event.stage)
        stage = PROGRESS_STAGES.get(event.stage)
        if window is None or stage is None:
            return False
        start, span = window
        self._position = max(self._position, start + span * min(max(event.fraction, 0.0), 1.0))
        now = self._clock()
        if self._last_at is not None and now - self._last_at < self._min_interval_s:
            return False
        self._last_at = now
        self._sink(BAND_START + (BAND_END - BAND_START) * self._position, _MESSAGES[stage], stage)
        return True
