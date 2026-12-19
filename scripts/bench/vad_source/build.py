"""The arms of plan section 3.5: which frames are speech, and how regions become <= 30 s windows.

An arm is a detector (which activity track opens and closes a region) plus faster-whisper's
region options plus one of two over-length rules:

* ``fw``: faster-whisper's own, inside ``get_speech_timestamps`` with ``max_speech_duration_s``
  = 30 s: the region is cut at the last silence of at least 98 ms before the limit, else just
  before it (``faster_whisper/vad.py``; its docstring says 100 ms, the code uses 98 ms).
* ``wx``: WhisperX's "Cut & Merge" (arXiv 2303.00747, section 3.2): the region is cut at the
  frame of minimum voice-activation score between half the window and the window, and the cut
  repeats on the rest; the score here is the any-speaker share of the segmentation chunks.

Both feed the same packer, faster-whisper's ``collect_chunks`` (``packing.windows_of``).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

import numpy as np

from vad_source.activity import SR, WINDOW_SAMPLES, Activity, speech_chunks, window_scores

if TYPE_CHECKING:
    from faster_whisper.vad import VadOptions

CHUNK_S = 30
WX_LOWER_S = 15
NO_LIMIT_S = float('inf')


@dataclass(frozen=True, slots=True)
class Arm:
    """A named region recipe. ``detector``: ``count`` (A1) or ``share`` (A2)."""

    name: str
    detector: str
    min_silence_ms: int = 2000
    min_speech_ms: int = 250
    pad_ms: int = 400
    split: str = 'fw'

    def __post_init__(self) -> None:
        """Validate the detector and split rule."""
        if self.detector not in ('count', 'share'):
            raise ValueError(f'unknown detector {self.detector!r}')
        if self.split not in ('fw', 'wx'):
            raise ValueError(f'unknown split rule {self.split!r}')

    def with_split(self, split: str) -> Arm:
        """Return a copy of this arm using the given split rule, with the rule appended to its name."""
        return replace(self, split=split, name=f'{self.name}/{split}')


def track_of(activity: Activity, detector: str) -> np.ndarray:
    """The per-frame score the detector thresholds."""
    if detector == 'count':
        return (activity.count >= 1).astype(np.float64)
    return activity.share


def vad_options(arm: Arm) -> VadOptions:
    """``VadOptions``: A1 opens and closes at 0.5 (no hysteresis), A2 at WhisperX's 0.5 / 0.363."""
    from faster_whisper.vad import VadOptions

    neg = 0.5 if arm.detector == 'count' else 0.363
    return VadOptions(
        threshold=0.5,
        neg_threshold=neg,
        min_speech_duration_ms=arm.min_speech_ms,
        min_silence_duration_ms=arm.min_silence_ms,
        speech_pad_ms=arm.pad_ms,
        max_speech_duration_s=CHUNK_S if arm.split == 'fw' else NO_LIMIT_S,
    )


def split_whisperx(
    chunks: list[dict[str, int]], score: np.ndarray, *, limit_s: int = CHUNK_S
) -> list[dict[str, int]]:
    """Split chunks longer than ``limit_s`` at the minimum of ``score``.

    ``score`` holds one value per 512 samples. Each cut falls between ``limit_s / 2`` and
    ``limit_s`` after the chunk start, and the remainder is cut again the same way.
    """
    limit, lower = limit_s * SR, (limit_s // 2) * SR
    out: list[dict[str, int]] = []
    for chunk in chunks:
        start, end = chunk['start'], chunk['end']
        while end - start > limit:
            first = -(-(start + lower) // WINDOW_SAMPLES)
            last = min((start + limit) // WINDOW_SAMPLES, len(score) - 1)
            cut = (first + int(np.argmin(score[first : last + 1]))) * WINDOW_SAMPLES
            out.append({'start': start, 'end': cut})
            start = cut
        out.append({'start': start, 'end': end})
    return out


def arm_chunks(activity: Activity, n_samples: int, arm: Arm) -> list[dict[str, int]]:
    """Speech chunks (sample ranges, each at most 30 s) of one arm over a file."""
    chunks = speech_chunks(track_of(activity, arm.detector), n_samples, vad_options(arm))
    if arm.split == 'wx':
        score = window_scores(activity.share, n_samples // WINDOW_SAMPLES + 1)
        chunks = split_whisperx(chunks, score)
    return chunks


def study_arms() -> list[Arm]:
    """A1, A2 and the A3 sweep of plan section 3.5 (pad x min silence on A1's detector)."""
    arms = [
        Arm('A1', 'count'),
        Arm('A2', 'share'),
    ]
    arms += [
        Arm(f'A3-pad{pad}-sil{sil}', 'count', min_silence_ms=sil, pad_ms=pad)
        for pad in (0, 100, 200, 400)
        for sil in (160, 500, 2000)
    ]
    return arms


def all_arms() -> list[Arm]:
    """Every study arm under both over-length rules, named ``<arm>/fw`` and ``<arm>/wx``."""
    return [arm.with_split(split) for arm in study_arms() for split in ('fw', 'wx')]


def arm_named(name: str) -> Arm:
    """The arm called ``name`` (``A1/fw``, ``A3-pad100-sil500/wx`` ...)."""
    for arm in all_arms():
        if arm.name == name:
            return arm
    raise KeyError(f'no arm {name!r}')
