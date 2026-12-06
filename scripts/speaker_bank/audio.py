"""Reading the bank's audio: 16 kHz mono 16-bit PCM WAV, read-only."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

from speaker_bank.errors import BankError

SAMPLE_RATE = 16_000


def read_wav(path: Path) -> np.ndarray:
    """The whole file as float32 in [-1, 1]; anything but 16 kHz mono s16 is an error."""
    with wave.open(str(path), 'rb') as fh:
        if (fh.getframerate(), fh.getnchannels(), fh.getsampwidth()) != (SAMPLE_RATE, 1, 2):
            raise BankError(f'{path}: expected 16 kHz mono 16-bit PCM')
        frames = fh.readframes(fh.getnframes())
    return np.frombuffer(frames, dtype='<i2').astype(np.float32) / 32768.0
