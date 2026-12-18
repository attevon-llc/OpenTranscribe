"""Snap cut points to quiet moments and set per-clip gains (the audio-dependent build step).

Layout (``compose.py``) only knows each clip's word-bounded core. Here every core gets a
pre-roll and post-roll: the lowest-energy 10 ms window inside the free room next to the core
(at least ``min_roll_s``, at most ``max_roll_s`` away), so a cut never lands inside a word
(the room is free of every speaker's words by construction, see ``clips.py``). Gains bring each
clip to ``target_lufs`` through the loudness function, limited so the peak stays below 0.95.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from .audio import SAMPLE_RATE, read_samples
from .compose import Placement
from .loudness import LoudnessFn

_WINDOW = SAMPLE_RATE // 100
_PEAK_LIMIT = 0.95


def quietest_edge(window: np.ndarray, core_first: bool) -> int | None:
    """Centre index in ``window`` of the lowest-RMS 10 ms stretch (``None`` if too short).

    Ties go to the stretch nearest the core: the last one for a pre-roll window (core at its
    right end), the first one when ``core_first`` (post-roll window, core at its left end).
    """
    half = _WINDOW // 2
    if len(window) < 2 * half + 1:
        return None
    sq = np.concatenate(([0.0], np.cumsum(window * window)))
    centres = np.arange(half, len(window) - half + 1)
    energy = (sq[centres + half] - sq[centres - half]) / (2 * half)
    best = np.flatnonzero(energy <= energy.min() * (1.0 + 1e-9) + 1e-15)
    return int(centres[best[0] if core_first else best[-1]])


def finalize_placements(
    placements: list[Placement],
    root: Path,
    loudness: LoudnessFn,
    target_lufs: float,
    min_roll_s: float,
    max_roll_s: float,
) -> None:
    """Fill ``pre``, ``post`` and ``gain_db`` of every placement in place."""
    lo_roll, hi_roll = int(min_roll_s * SAMPLE_RATE), int(max_roll_s * SAMPLE_RATE)
    half = _WINDOW // 2
    for pl in placements:
        c = pl.clip
        pre_cap, post_cap = min(c.pre_room, hi_roll), min(c.post_room, hi_roll)
        if min(pre_cap, post_cap) < lo_roll:
            raise ValueError(f'{c.meeting}@{c.start}: room around the clip is under the min roll')
        span = read_samples(root / c.audio_rel, c.start - pre_cap, pre_cap + c.n_samples + post_cap)
        centre = quietest_edge(span[: pre_cap - lo_roll + half], False)
        pl.pre = lo_roll if centre is None else pre_cap - centre
        core_end = pre_cap + c.n_samples
        centre = quietest_edge(span[core_end + lo_roll - half :], True)
        pl.post = lo_roll if centre is None else lo_roll - half + centre
        pl.post = min(pl.post, post_cap)
        pl.gain_db = gain_for(span[pre_cap - pl.pre : core_end + pl.post], loudness, target_lufs)


def gain_for(clip: np.ndarray, loudness: LoudnessFn, target_lufs: float) -> float:
    """Gain in dB that brings ``clip`` to ``target_lufs`` without exceeding the peak limit."""
    lufs = loudness(clip)
    gain = 0.0 if lufs is None else target_lufs - lufs
    peak = float(np.max(np.abs(clip))) if clip.size else 0.0
    if peak > 0 and peak * 10.0 ** (gain / 20.0) > _PEAK_LIMIT:
        gain = 20.0 * float(np.log10(_PEAK_LIMIT / peak))
    return round(gain, 3)
