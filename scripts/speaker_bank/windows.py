"""The embedding window rule and pooling, as the app and the engine apply them.

A port of ``fit_to_window`` in ``backend/app/services/native_embedding_client.py`` (issue #571;
``engine/crates/ot-engine-diar/src/embed.rs`` is the Rust port of the same rule). It is restated
here because that module imports the app's settings and cannot be imported on the host;
``test_speaker_bank_windows.py`` asserts it equals the app's function on the same lengths, and
the policy digest in ``keys.py`` pins the numbers (window 10 s, repeat-fill, 60 tiles).
"""

from __future__ import annotations

import numpy as np

WINDOW_SAMPLES = 160_000  # 10 s at 16 kHz: the model's fixed window
MAX_TILES = 60


def fit_to_window(samples: np.ndarray) -> list[np.ndarray]:
    """Cut a waveform into windows of exactly ``WINDOW_SAMPLES``; empty input gives none.

    Shorter than a window: the clip is repeated to fill it (padding with silence pools silence).
    One window or longer: evenly spaced full windows, the last one ending at the clip's end.
    """
    flat = np.ascontiguousarray(np.asarray(samples, dtype=np.float32).reshape(-1))
    if flat.size == 0:
        return []
    if flat.size < WINDOW_SAMPLES:
        repeats = int(np.ceil(WINDOW_SAMPLES / flat.size))
        return [np.ascontiguousarray(np.tile(flat, repeats)[:WINDOW_SAMPLES])]
    count = min(max(flat.size // WINDOW_SAMPLES, 1), MAX_TILES)
    starts = np.linspace(0, flat.size - WINDOW_SAMPLES, count).astype(int)
    return [np.ascontiguousarray(flat[s : s + WINDOW_SAMPLES]) for s in starts]


def pool_unit(vectors: np.ndarray) -> tuple[np.ndarray, float] | None:
    """Mean of the L2-normalised rows, re-normalised, and the mean pairwise cosine of the rows.

    Returns ``None`` when no row has a direction or the mean cancels out. With one row the
    quality is 1.0 (a single window agrees with itself).
    """
    arr = np.asarray(vectors, dtype=np.float64).reshape(-1, vectors.shape[-1])
    norms = np.linalg.norm(arr, axis=1)
    keep = np.isfinite(norms) & (norms > 0)
    if not keep.any():
        return None
    unit = arr[keep] / norms[keep, None]
    mean = unit.mean(axis=0)
    length = float(np.linalg.norm(mean))
    if length <= 0 or not np.isfinite(length):
        return None
    n = unit.shape[0]
    quality = 1.0 if n == 1 else float((unit @ unit.T).sum() - n) / (n * (n - 1))
    return (mean / length).astype(np.float32), quality
