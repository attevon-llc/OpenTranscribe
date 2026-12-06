"""Reading the bank's audio: 16 kHz 16-bit PCM WAV, mono or stereo, read-only."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

from speaker_bank.errors import BankError

SAMPLE_RATE = 16_000


def read_wav(path: Path) -> np.ndarray:
    """The whole file as mono float32 in [-1, 1].

    Stereo is averaged to mono, the same downmix as the app's ``ffmpeg -ac 1`` (AMI's
    ES2010d.Mix-Headset.wav is stereo with identical channels). Any other rate, width or
    channel count is an error.
    """
    with wave.open(str(path), 'rb') as fh:
        channels = fh.getnchannels()
        if (fh.getframerate(), fh.getsampwidth()) != (SAMPLE_RATE, 2) or channels not in (1, 2):
            raise BankError(f'{path}: expected 16 kHz mono or stereo 16-bit PCM')
        frames = fh.readframes(fh.getnframes())
    samples = np.frombuffer(frames, dtype='<i2').astype(np.float32)
    if channels == 2:
        samples = samples.reshape(-1, 2).mean(axis=1, dtype=np.float32)
    return samples / 32768.0
