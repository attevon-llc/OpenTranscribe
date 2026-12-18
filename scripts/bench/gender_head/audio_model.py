"""The wav2vec2 audio model's results on the same speakers, read from ``oracle_gender.py`` output.

``oracle_gender.py --set ...`` (SX-L1, CPU) writes ``outputs.json`` with one entry per reference
speaker: its vote label (``male``/``female``), confidence and the per-clip probabilities. This
module only reads that file; it never loads the model.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

_LETTER = {'male': 'M', 'female': 'F'}


@dataclass(frozen=True, slots=True)
class AudioSpeaker:
    """One reference speaker's audio-model result: label, confidence, true sex and per-clip agreement."""

    label: str | None
    confidence: float | None
    sex: str | None
    clips: list[tuple[float, bool]]  # (clip seconds, clip label matches the sex)


def load_outputs(path: Path) -> dict[tuple[str, str], AudioSpeaker]:
    """``{(recording, reference speaker): result}`` from an oracle ``outputs.json``."""
    doc: dict[str, Any] = json.loads(path.read_text(encoding='utf-8'))
    out: dict[tuple[str, str], AudioSpeaker] = {}
    for sp in doc['speakers']:
        sex = _LETTER.get(sp.get('sex') or '')
        clips = []
        for clip in sp['clips']:
            probs = clip['probs']
            label = 'M' if probs['male'] >= probs['female'] else 'F'
            clips.append((float(clip['end'] - clip['start']), label == sex))
        out[(sp['recording'], sp['speaker'])] = AudioSpeaker(
            _LETTER.get(sp['label'] or ''), sp['confidence'], sex, clips
        )
    return out


def clip_arrays(speakers: list[AudioSpeaker]) -> tuple[np.ndarray, np.ndarray]:
    """``(seconds, correct)`` over every clip of ``speakers``."""
    pairs = [c for sp in speakers for c in sp.clips]
    return (
        np.array([s for s, _ in pairs], dtype=np.float64),
        np.array([ok for _, ok in pairs], dtype=bool),
    )
