"""Deterministic 16 kHz mono PCM16 helpers: WAV read/write, gain, fades.

Everything here is pure numpy on integer sample positions, so the same inputs give the same
bytes on the same numpy build. WAV I/O uses the standard-library ``wave`` module (RIFF PCM).
"""

from __future__ import annotations

import hashlib
import wave
from pathlib import Path

import numpy as np

SAMPLE_RATE = 16_000
_PEAK_LIMIT = 0.95


def read_samples(path: Path, start: int, n_samples: int) -> np.ndarray:
    """Read ``n_samples`` mono 16 kHz PCM16 samples starting at sample ``start`` as float64.

    Raises:
        ValueError: if the file is not 16 kHz mono 16-bit, or the span runs past the end.
    """
    with wave.open(str(path), 'rb') as w:
        if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (1, 2, SAMPLE_RATE):
            raise ValueError(f'{path}: expected 16 kHz mono PCM16')
        if start < 0 or start + n_samples > w.getnframes():
            raise ValueError(f'{path}: span {start}+{n_samples} outside {w.getnframes()} frames')
        w.setpos(start)
        raw = w.readframes(n_samples)
    return np.frombuffer(raw, dtype='<i2').astype(np.float64) / 32768.0


def write_wav(path: Path, samples: np.ndarray) -> str:
    """Write float samples in [-1, 1] as 16 kHz mono PCM16; return the sha256 of the file."""
    pcm = np.clip(np.rint(samples * 32767.0), -32768, 32767).astype('<i2')
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm.tobytes())
    return sha256_file(path)


def sha256_file(path: Path) -> str:
    """Return the hex sha256 of a file, read in 1 MiB blocks."""
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def normalise_rms(clip: np.ndarray, target_dbfs: float) -> np.ndarray:
    """Scale ``clip`` to ``target_dbfs`` RMS, never letting the peak exceed 0.95 full scale."""
    rms = float(np.sqrt(np.mean(clip * clip))) if clip.size else 0.0
    if rms < 1e-9:
        return clip
    gain: float = float(10.0 ** (target_dbfs / 20.0)) / rms
    peak = float(np.max(np.abs(clip)))
    if peak * gain > _PEAK_LIMIT:
        gain = _PEAK_LIMIT / peak
    return clip * gain


def apply_fades(clip: np.ndarray, fade_samples: int) -> np.ndarray:
    """Apply raised-cosine fade-in and fade-out of ``fade_samples`` (clamped to half the clip)."""
    n = min(fade_samples, clip.size // 2)
    if n <= 0:
        return clip
    ramp = 0.5 - 0.5 * np.cos(np.pi * (np.arange(n) + 0.5) / n)
    out = clip.copy()
    out[:n] *= ramp
    out[-n:] *= ramp[::-1]
    return out
