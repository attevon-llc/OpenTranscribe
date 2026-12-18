"""Room-tone bed: real non-speech audio from the source meetings under the whole conversation.

Quiet spans (no annotated speech within 0.5 s, see ``clips.py``) of the meetings that supply the
speakers are joined with equal-power crossfades so the stitch never contains digital silence.
Each span is checked for transients and gain-matched with the same R128 measurement as the
speech, ``snr_db`` (the measured median of real meetings) below the speech target.
"""

from __future__ import annotations

import random
from pathlib import Path
from typing import Any

import numpy as np

from .audio import SAMPLE_RATE, read_samples
from .clips import QuietRegion
from .finalize import gain_for
from .loudness import LoudnessFn


class SeededRandom(random.Random):
    """Seeded generator for reproducible fixtures; never used for secrets."""


XFADE_S = 0.1
SEGMENT_S = (2.0, 4.0)
_FRAME = SAMPLE_RATE // 40
_TRANSIENT_DB = 9.0
_MAX_TRIES = 200


def _is_steady(x: np.ndarray) -> bool:
    n = len(x) // _FRAME * _FRAME
    if n < 2 * _FRAME:
        return False
    db = 10.0 * np.log10(np.mean(x[:n].reshape(-1, _FRAME) ** 2, axis=1) + 1e-12)
    return bool(db.max() <= np.median(db) + _TRANSIENT_DB)


def build_bed(
    quiet: list[QuietRegion],
    total_samples: int,
    seed: int,
    root: Path,
    loudness: LoudnessFn,
    bed_lufs: float,
) -> list[dict[str, Any]]:
    """Choose seeded quiet segments covering ``total_samples``; return manifest records.

    Raises:
        ValueError: no usable quiet region exists.
    """
    if not quiet:
        raise ValueError('no quiet (speech-free) region available for the room-tone bed')
    rng = SeededRandom(f'{seed}:bed')
    xfade = int(XFADE_S * SAMPLE_RATE)
    out: list[dict[str, Any]] = []
    offset = 0
    tries = 0
    while not out or out[-1]['offset'] + out[-1]['n_samples'] < total_samples:
        tries += 1
        if tries > _MAX_TRIES * (len(out) + 1):
            raise ValueError('could not find steady room-tone segments for the bed')
        region = quiet[rng.randrange(len(quiet))]
        s, e = region.intervals[rng.randrange(len(region.intervals))]
        want = int(rng.uniform(*SEGMENT_S) * SAMPLE_RATE)
        n = min(want, e - s)
        start = s + rng.randrange(e - s - n + 1)
        samples = read_samples(root / region.audio_rel, start, n)
        if not _is_steady(samples):
            continue
        out.append(
            {
                'dataset': region.dataset,
                'meeting': region.meeting,
                'audio_rel': region.audio_rel,
                'source_sha256': region.sha256,
                'src_start': start,
                'n_samples': n,
                'offset': offset,
                'gain_db': gain_for(samples, loudness, bed_lufs),
            }
        )
        offset += n - xfade
    return out
