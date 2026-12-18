"""Silero regions by faster-whisper's own code, over PCM that is already decoded and stored.

The window dumps of a baseline-3 run hold the audio faster-whisper decoded as s16 PCM
(``wn_hyp_files.pcm_s16``: exactly ``s16 / 32768``). Running ``get_speech_timestamps`` over that
PCM gives what the pipeline's VAD stage returns for the same file, with no decode and no GPU.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

# The app's batched call (backend/app/services/transcription/config.py, transcriber.py): a dict that keeps
# the caller's silence and speech minimums; the pipeline forces max_speech_duration_s = 30.
A0_OPTIONS: dict[str, Any] = {
    'threshold': 0.5,
    'min_speech_duration_ms': 250,
    'min_silence_duration_ms': 2000,
    'speech_pad_ms': 400,
    'max_speech_duration_s': 30,
}
# The batched pipeline's own defaults (vad_parameters=None), the control of run-baseline3.sh.
A0P_OPTIONS: dict[str, Any] = {
    'threshold': 0.5,
    'min_speech_duration_ms': 0,
    'min_silence_duration_ms': 160,
    'speech_pad_ms': 400,
    'max_speech_duration_s': 30,
}


def read_pcm(path: Path) -> np.ndarray:
    """The dump's audio as faster-whisper's float32 samples."""
    return np.fromfile(path, dtype='<i2').astype(np.float32) / np.float32(32768.0)


def speech_chunks(audio: np.ndarray, options: dict[str, Any]) -> list[dict[str, int]]:
    """faster-whisper 1.2.1 ``get_speech_timestamps`` (Silero v6, ONNX, CPU) with ``options``."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    chunks: list[dict[str, int]] = get_speech_timestamps(audio, VadOptions(**options))
    return chunks
