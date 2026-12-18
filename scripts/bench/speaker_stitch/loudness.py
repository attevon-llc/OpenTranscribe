"""Integrated loudness (ITU-R BS.1770 / EBU R128) measured with the pinned FFmpeg ``ebur128``.

Nothing here implements the K-weighting or gating itself: the maintained FFmpeg filter does
(FFmpeg docs, "ebur128"). Measurements run only while a conversation is being *built*; the
resulting gains are stored in the manifest, so rendering needs no FFmpeg and stays bit-exact.
The FFmpeg must be the repository's pinned build (``backend/docker/ffmpeg.sh``) extracted from
the image, never the host's: pass its directory (containing ``bin/`` and ``lib/``).
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Callable
from pathlib import Path

import numpy as np

from .audio import SAMPLE_RATE

LoudnessFn = Callable[[np.ndarray], float | None]
_SUMMARY = re.compile(r'Integrated loudness:\s*\n\s*I:\s*(-?[\d.]+|-inf) LUFS')
_SILENT_LUFS = -69.0


def ffmpeg_loudness(ffmpeg_dir: Path, timeout_s: float = 60.0) -> LoudnessFn:
    """Return a function measuring integrated LUFS of float mono 16 kHz samples.

    The function returns ``None`` when the audio is too short or too quiet for the gated
    measurement to produce a value (EBU R128 needs at least one 400 ms block above -70 LUFS).
    """
    exe = ffmpeg_dir / 'bin' / 'ffmpeg'
    env = {**os.environ, 'LD_LIBRARY_PATH': str(ffmpeg_dir / 'lib')}

    def measure(samples: np.ndarray) -> float | None:
        pcm = np.clip(np.rint(samples * 32767.0), -32768, 32767).astype('<i2').tobytes()
        proc = subprocess.run(
            [
                str(exe),
                '-hide_banner',
                '-nostats',
                '-f',
                's16le',
                '-ar',
                str(SAMPLE_RATE),
                '-ac',
                '1',
                '-i',
                'pipe:0',
                '-af',
                'ebur128=framelog=quiet',
                '-f',
                'null',
                '-',
            ],
            input=pcm,
            capture_output=True,
            env=env,
            timeout=timeout_s,
            check=True,
        )
        match = _SUMMARY.search(proc.stderr.decode(errors='replace'))
        if not match or match.group(1) == '-inf':
            return None
        value = float(match.group(1))
        return None if value <= _SILENT_LUFS else value

    return measure
