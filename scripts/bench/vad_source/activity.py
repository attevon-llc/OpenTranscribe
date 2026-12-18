"""Per-frame speech activity of pyannote segmentation-3.0 chunks, and the regions built from it.

Frame grid (speakrs 0.8.1): ``FRAME_STEP_SECONDS`` / ``FRAME_DURATION_SECONDS`` are
``src/pipeline/config.rs:986-988``; chunk ``i`` starts at output frame
``round(chunk_start_s / step)`` (``src/pipeline/types/layout.rs:82-104``); frame ``f`` is timed by
its middle, ``f * step + duration / 2`` (``src/segment.rs:94``), which is what the diarization's
own turns use, so windows cut here sit on the same grid as the turns.

The count track is speakrs' ``aggregate_speaker_count`` (``src/reconstruct.rs:310-366``): the
mean over the covering chunks of the per-frame speaker count, rounded ties-to-even with a 1e-6
band. The share track is the fraction of covering chunks in which any speaker is active.

Regions go through faster-whisper 1.2.1's own ``get_speech_timestamps`` (``faster_whisper/vad.py``)
so min silence, min speech, padding and the 30 s split are its code, not a copy: the activity
stands in for Silero's probabilities by patching ``get_vad_model`` for the call.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import cast
from unittest import mock

import numpy as np

FRAME_STEP_S = 0.016875
FRAME_DURATION_S = 0.0619375
SR = 16000
WINDOW_SAMPLES = 512  # the Silero frame faster-whisper's post-processing is written for
_TIE_EPS = 1e-6


@dataclass(frozen=True, slots=True)
class Activity:
    """Per output frame: ``count`` (speakrs' rounded mean speaker count) and ``share`` in [0, 1]."""

    count: np.ndarray
    share: np.ndarray


def start_frames(chunk_start_s: np.ndarray) -> np.ndarray:
    """Output frame of each chunk's first frame (speakrs ``chunk_start_frames``)."""
    return np.floor(np.asarray(chunk_start_s, dtype=np.float64) / FRAME_STEP_S + 0.5).astype(
        np.int64
    )


def round_ties_even(value: np.ndarray) -> np.ndarray:
    """Speakrs ``round_ties_even``: ties within 1e-6 of .5 go to the even neighbour."""
    lower = np.floor(value)
    fraction = value - lower
    even = np.where(lower % 2 == 0, lower, lower + 1.0)
    return cast(
        np.ndarray,
        np.where(
            fraction < 0.5 - _TIE_EPS,
            lower,
            np.where(fraction > 0.5 + _TIE_EPS, np.ceil(value), even),
        ),
    )


def aggregate(segmentation_u8: np.ndarray, chunk_start_s: np.ndarray) -> Activity:
    """Count and share tracks over the output frames the chunks cover (``[chunks, frames, speakers]``)."""
    seg = np.asarray(segmentation_u8)
    if seg.ndim != 3:
        raise ValueError(f'segmentation must be [chunks, frames, speakers], got {seg.shape}')
    starts = start_frames(chunk_start_s)
    n_frames = seg.shape[1]
    total = int(starts.max()) + n_frames if len(starts) else 0
    numerator = np.zeros(total, dtype=np.float32)
    any_active = np.zeros(total, dtype=np.float32)
    weight = np.zeros(total, dtype=np.float32)
    per_frame = seg.sum(axis=2, dtype=np.float32)
    for chunk, start in enumerate(starts):
        span = slice(int(start), int(start) + n_frames)
        numerator[span] += per_frame[chunk]
        any_active[span] += per_frame[chunk] > 0
        weight[span] += 1.0
    covered = weight > 0
    safe = np.where(covered, weight, np.float32(1.0))
    count = np.where(covered, np.maximum(round_ties_even(numerator / safe), 0.0), 0.0)
    return Activity(count=count.astype(np.int64), share=(any_active / safe).astype(np.float64))


def frame_start_s(frame: int | np.ndarray) -> float | np.ndarray:
    """Time of the middle of a frame, the edge between two frames' spans."""
    return frame * FRAME_STEP_S + 0.5 * FRAME_DURATION_S


def frame_runs(mask: Sequence[bool] | np.ndarray) -> list[tuple[float, float]]:
    """``(start_s, end_s)`` of each run of True frames; a frame spans its middle to the next one's."""
    values = np.asarray(mask, dtype=bool)
    padded = np.concatenate(([False], values, [False]))
    edges = np.flatnonzero(padded[1:] != padded[:-1])
    return [
        (float(frame_start_s(first)), float(frame_start_s(end)))
        for first, end in zip(edges[::2], edges[1::2], strict=True)
    ]


def window_scores(track: np.ndarray, n_windows: int) -> np.ndarray:
    """Mean of ``track`` (one value per frame) over each 512-sample window: Silero's frame size.

    Exact area under the piecewise-constant track, so a boundary inside a window weighs by the
    time on each side. Before the first frame's middle and after the last frame the value is 0.
    """
    values = np.asarray(track, dtype=np.float64)
    knots = frame_start_s(np.arange(len(values) + 1))
    cumulative = np.concatenate(([0.0], np.cumsum(values * FRAME_STEP_S)))
    edges = np.arange(n_windows + 1) * (WINDOW_SAMPLES / SR)
    integral = np.interp(edges, knots, cumulative)
    return np.asarray(np.diff(integral) / (WINDOW_SAMPLES / SR))


class _TrackModel:
    """Stands in for faster-whisper's Silero model: the activity track is its probability."""

    def __init__(self, track: np.ndarray) -> None:
        self._track = track

    def __call__(self, audio: np.ndarray, *_args: object, **_kwargs: object) -> np.ndarray:
        return window_scores(self._track, audio.shape[0] // WINDOW_SAMPLES)


def speech_chunks(track: np.ndarray, n_samples: int, options: object) -> list[dict[str, int]]:
    """faster-whisper's ``get_speech_timestamps`` over ``track`` for a file of ``n_samples``.

    ``options`` is a ``faster_whisper.vad.VadOptions``. The audio argument only carries its
    length (the model is replaced), so no audio is read.
    """
    from faster_whisper import vad

    with mock.patch.object(vad, 'get_vad_model', lambda: _TrackModel(track)):
        chunks: list[dict[str, int]] = vad.get_speech_timestamps(
            np.zeros(n_samples, dtype=np.float32), options
        )
    return chunks
