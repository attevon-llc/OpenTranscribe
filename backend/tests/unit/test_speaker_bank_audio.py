"""Speaker bank audio reader: what it accepts, how it downmixes, and what it refuses."""

from __future__ import annotations

import sys
import wave
from pathlib import Path

import numpy as np
import pytest

_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from speaker_bank.audio import read_wav
from speaker_bank.errors import BankError


def _write(path: Path, samples: np.ndarray, *, rate: int = 16_000, width: int = 2) -> Path:
    channels = 1 if samples.ndim == 1 else samples.shape[1]
    with wave.open(str(path), "wb") as fh:
        fh.setnchannels(channels)
        fh.setsampwidth(width)
        fh.setframerate(rate)
        fh.writeframes(samples.astype("<i2").tobytes())
    return path


@pytest.mark.unit
def test_mono_is_read_as_float_in_unit_range(tmp_path):
    out = read_wav(_write(tmp_path / "m.wav", np.array([0, 16384, -32768], dtype=np.int16)))
    assert out.dtype == np.float32
    assert out.tolist() == [0.0, 0.5, -1.0]


@pytest.mark.unit
def test_stereo_is_downmixed_by_averaging_the_channels(tmp_path):
    # AMI ES2010d.Mix-Headset.wav ships as stereo with identical channels.
    stereo = np.array([[100, 300], [-200, -200], [32767, 32767]], dtype=np.int16)
    out = read_wav(_write(tmp_path / "s.wav", stereo))
    assert out.shape == (3,)
    np.testing.assert_array_equal(out, np.array([200, -200, 32767], dtype=np.float32) / 32768.0)


@pytest.mark.unit
@pytest.mark.parametrize(("rate", "channels"), [(8_000, 1), (16_000, 3)])
def test_other_rates_and_channel_counts_are_refused(tmp_path, rate, channels):
    samples = np.zeros((4, channels) if channels > 1 else 4, dtype=np.int16)
    with pytest.raises(BankError, match="expected 16 kHz"):
        read_wav(_write(tmp_path / "x.wav", samples, rate=rate))
