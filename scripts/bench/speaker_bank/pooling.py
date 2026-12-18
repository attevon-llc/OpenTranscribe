"""The poolings of one diarization run's voiceprints, recomputed from a chunk key's stored tensors.

Two centroid definitions exist for the same model (SX-3 plan section 4.2):

* **P-A**, VBx-weighted mean of the clustering *training rows*: pyannote's
  ``VBxClustering`` (``W = gamma[:, pi > 1e-7]``, ``centroids = W.T @ train / W.sum(0)``) and
  speakrs' ``weighted_centroids``. This is what v0.7.0 stored.
* **P-B**, the unweighted mean of every chunk embedding assigned to the cluster, L2-normalised:
  speakrs 0.8.1 ``DiarizationResult::speaker_centroids`` (``src/pipeline/types/speakers.rs``).
  A negative cluster id marks an inactive or unassigned slot and a non-finite embedding is
  skipped, exactly as there; sums are float64.

Both read the raw 256-column embeddings (PLDA only appears inside clustering), so the result is
in the same space as an ``Embed`` vector. Variants of P-B (clean-frame floor, clean-frame weight)
are reported, never stored.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

# pyannote's ``VBxClustering``: speakers whose VBx prior is above this survive.
KEEP_PI = 1e-7
# pyannote ``filter_embeddings``: a slot trains only with this share of the chunk as clean frames.
MIN_ACTIVE_RATIO = 0.2

VARIANTS = ('pb', 'pb_floor', 'pb_clean')


@dataclass(frozen=True, slots=True)
class Pooled:
    """Unit centroids per cluster; ``valid`` is False where no usable slot (or a zero mean)."""

    vectors: np.ndarray
    counts: np.ndarray
    valid: np.ndarray


def pool_slots(
    embeddings: np.ndarray,
    hard_clusters: np.ndarray,
    num_clusters: int | None = None,
    weights: np.ndarray | None = None,
) -> Pooled:
    """P-B: mean of the assigned, finite chunk embeddings per cluster, then L2.

    Args:
        embeddings: ``[chunks, slots, dim]`` raw chunk embeddings.
        hard_clusters: ``[chunks, slots]`` cluster id per slot; negative = unassigned.
        num_clusters: Rows to return (default: highest id + 1).
        weights: Optional ``[chunks, slots]`` slot weights; slots with weight <= 0 are skipped.
    """
    emb = np.asarray(embeddings, dtype=np.float64)
    clusters = np.asarray(hard_clusters)
    count = num_clusters if num_clusters is not None else int(clusters.max(initial=-1)) + 1
    sums = np.zeros((count, emb.shape[-1]))
    counts = np.zeros(count, dtype=np.int64)
    usable = (clusters >= 0) & (clusters < count) & np.isfinite(emb).all(axis=-1)
    if weights is not None:
        usable &= np.asarray(weights) > 0
    for chunk, slot in zip(*np.nonzero(usable), strict=True):
        w = 1.0 if weights is None else float(weights[chunk, slot])
        sums[clusters[chunk, slot]] += w * emb[chunk, slot]
        counts[clusters[chunk, slot]] += 1
    norms = np.linalg.norm(sums, axis=1)
    valid = (counts > 0) & (norms > 0)
    unit = np.where(valid[:, None], sums / np.where(norms > 0, norms, 1.0)[:, None], 0.0)
    return Pooled(unit.astype(np.float32), counts, valid)


def vbx_weighted(
    embeddings: np.ndarray,
    train_chunk_idx: np.ndarray,
    train_speaker_idx: np.ndarray,
    vbx_gamma: np.ndarray,
    vbx_pi: np.ndarray,
    keep_pi: float = KEEP_PI,
) -> np.ndarray:
    """P-A: raw (un-normalised) gamma-weighted mean of the training rows, one row per kept speaker."""
    train = np.asarray(embeddings, dtype=np.float64)[train_chunk_idx, train_speaker_idx]
    kept = np.flatnonzero(np.asarray(vbx_pi) > keep_pi)
    gamma = np.asarray(vbx_gamma, dtype=np.float64)[:, kept]
    return np.asarray((gamma.T @ train) / np.maximum(gamma.sum(axis=0), 1e-8)[:, None])


def clean_frames(segmentation_u8: np.ndarray) -> np.ndarray:
    """``[chunks, slots]`` count of frames where that slot is the only active speaker."""
    seg = np.asarray(segmentation_u8)
    single = seg.sum(axis=2, keepdims=True) == 1
    return np.asarray((seg * single).sum(axis=1))


def slot_weights(variant: str, segmentation_u8: np.ndarray) -> np.ndarray:
    """Weights of a P-B variant: ``floor`` keeps slots with enough clean frames, ``clean`` weighs by them."""
    clean = clean_frames(segmentation_u8)
    if variant == 'floor':
        return np.asarray((clean >= MIN_ACTIVE_RATIO * segmentation_u8.shape[1]).astype(np.float64))
    if variant == 'clean':
        return clean.astype(np.float64)
    raise ValueError(f'unknown P-B variant {variant!r}')
