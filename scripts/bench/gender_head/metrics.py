"""Calibration and accuracy metrics for the head and the audio model, on equal footing.

The only hand-written metrics of the study (everything else is scikit-learn): equal-mass ECE and
the bucketed accuracy. Each has a red-first test showing it can fail.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

BUCKET_EDGES_S = (1.0, 2.0, 5.0, 10.0, math.inf)
ECE_BINS = 10


def ece(confidence: np.ndarray, correct: np.ndarray, bins: int = ECE_BINS) -> float:
    """Expected calibration error over equal-mass bins of the confidence of the predicted class."""
    conf = np.asarray(confidence, dtype=np.float64)
    hit = np.asarray(correct, dtype=np.float64)
    if conf.shape != hit.shape or conf.ndim != 1:
        raise ValueError('confidence and correct must be 1-d arrays of the same length')
    if conf.size == 0:
        raise ValueError('ECE of an empty set is undefined')
    order = np.argsort(conf, kind='stable')
    total = 0.0
    for chunk in np.array_split(order, min(bins, conf.size)):
        total += chunk.size / conf.size * abs(float(hit[chunk].mean() - conf[chunk].mean()))
    return total


def reliability(
    confidence: np.ndarray, correct: np.ndarray, bins: int = ECE_BINS
) -> list[dict[str, Any]]:
    """One row per equal-mass bin: count, mean confidence, accuracy."""
    conf = np.asarray(confidence, dtype=np.float64)
    hit = np.asarray(correct, dtype=np.float64)
    order = np.argsort(conf, kind='stable')
    return [
        {
            'n': int(chunk.size),
            'confidence': float(conf[chunk].mean()),
            'accuracy': float(hit[chunk].mean()),
        }
        for chunk in np.array_split(order, min(bins, conf.size))
        if chunk.size
    ]


def brier(p_male: np.ndarray, is_male: np.ndarray) -> float:
    """Mean squared error of the male probability against the 0/1 truth."""
    return float(np.mean((np.asarray(p_male, dtype=np.float64) - np.asarray(is_male)) ** 2))


def recall_by_class(truth: list[str], predicted: list[str | None]) -> dict[str, float | None]:
    """Recall of ``M`` and ``F``; an abstention (``None``) counts as a miss, never as a hit."""
    out: dict[str, float | None] = {}
    for label in ('M', 'F'):
        idx = [i for i, t in enumerate(truth) if t == label]
        out[label] = (sum(predicted[i] == label for i in idx) / len(idx)) if idx else None
    return out


def accuracy_by_bucket(
    seconds: np.ndarray, correct: np.ndarray, edges: tuple[float, ...] = BUCKET_EDGES_S
) -> list[dict[str, Any]]:
    """Accuracy per speech-duration bucket ``[lo, hi)`` between consecutive ``edges``."""
    sec = np.asarray(seconds, dtype=np.float64)
    hit = np.asarray(correct, dtype=np.float64)
    rows = []
    for lo, hi in zip(edges[:-1], edges[1:], strict=True):
        mask = (sec >= lo) & (sec < hi)
        rows.append(
            {
                'lo_s': lo,
                'hi_s': None if math.isinf(hi) else hi,
                'n': int(mask.sum()),
                'accuracy': float(hit[mask].mean()) if mask.any() else None,
            }
        )
    return rows
