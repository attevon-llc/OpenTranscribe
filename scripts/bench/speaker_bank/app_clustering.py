"""The app's two speaker-placement rules, restated in numpy over bank vectors (plan rows X-2, X-4).

Neither v0.7.0 rule can be imported on the host any more (the batch rule now runs in the engine's
``Embed.Cluster``), so each is restated here from its v0.7.0 source and pinned by tests:

* **Batch rule** (v0.7.0's ``compute_similarity_groups``, ``services/clustering/similarity.py``):
  unit-normalise, full cosine similarity matrix, ``dist = clip(1 - sim, 0, 2)``, scipy
  ``linkage(method="complete")``, ``fcluster(t = 1 - threshold, criterion="distance")``. v0.7.0
  computed the matrix in float32 on the CPU below 500 speakers and in **float16 on the GPU from
  500 up** (v0.7.0's ``SPEAKER_CLUSTERING_GPU_MIN_SPEAKERS``); ``precision="fp16"`` emulates the
  second on the CPU: half-precision normalisation, a half-precision product accumulated in float32
  (cuBLAS half GEMM with a float32 compute type) and rounded to half. The emulation is an
  assumption about the accumulator width, so the result bounds the effect and does not reproduce a
  particular GPU.
* **Upload-time rule** (``find_or_create_cluster`` in ``assignment.py`` and
  ``update_cluster_centroid`` in ``centroids.py``): each new speaker joins the cluster whose
  centroid is most similar when that similarity is at least ``threshold``, else it starts a
  cluster; a centroid is the L2-normalised mean of its members. Verified-member weighting,
  cross-gender bar, blocks and corrections are omitted: the bank's vectors carry none of them.

Docs: https://docs.scipy.org/doc/scipy/reference/generated/scipy.cluster.hierarchy.linkage.html
(``complete``), numpy's ``float16`` type: https://numpy.org/doc/stable/user/basics.types.html.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

import numpy as np
from scipy.cluster.hierarchy import fcluster, linkage
from scipy.spatial.distance import squareform

Precision = Literal['fp32', 'fp16']
EPS = 1e-8  # the app's norm clamp


def _unit_rows(vectors: np.ndarray, dtype: type[np.floating]) -> np.ndarray:
    rows = np.asarray(vectors, dtype=dtype)
    norms = np.linalg.norm(rows.astype(np.float32), axis=1, keepdims=True).astype(dtype)
    return np.asarray(rows / np.maximum(norms, dtype(EPS)))


def similarity_matrix(vectors: np.ndarray, precision: Precision = 'fp32') -> np.ndarray:
    """Pairwise cosine similarity as the app computes it, as a float32 ``[n, n]`` array."""
    if precision == 'fp32':
        unit = _unit_rows(vectors, np.float32)
        return np.asarray(unit @ unit.T)
    if precision == 'fp16':
        half = _unit_rows(vectors, np.float16)
        product = half.astype(np.float32) @ half.astype(np.float32).T
        return product.astype(np.float16).astype(np.float32)
    raise ValueError(f'unknown precision {precision!r}; expected fp32 or fp16')


def distance_matrix(similarity: np.ndarray) -> np.ndarray:
    """The app's float32 distance matrix: symmetrised, ``clip(1 - sim, 0, 2)``, zero diagonal."""
    sim = similarity.astype(np.float32, copy=True)
    np.fill_diagonal(sim, 1.0)
    sim = np.maximum(sim, sim.T)
    dist = np.clip(1.0 - sim, 0.0, 2.0)
    np.fill_diagonal(dist, 0.0)
    return np.asarray(dist)


def complete_linkage(similarity: np.ndarray) -> np.ndarray:
    """Return scipy's complete-linkage matrix ``Z`` of the app's distances (two rows or more)."""
    return np.asarray(
        linkage(squareform(distance_matrix(similarity), checks=False), method='complete')
    )


def complete_linkage_groups(similarity: np.ndarray, threshold: float) -> np.ndarray:
    """Cluster labels ``0..k-1`` of the batch rule for a precomputed similarity matrix."""
    n = similarity.shape[0]
    if n < 2:
        return np.zeros(n, dtype=np.int64)
    labels = fcluster(complete_linkage(similarity), t=1.0 - threshold, criterion='distance')
    return np.unique(labels, return_inverse=True)[1].astype(np.int64)


def flipped_pairs(first: np.ndarray, second: np.ndarray, threshold: float) -> int:
    """Pairs ``i < j`` that are above the threshold in one matrix and below it in the other."""
    above_a, above_b = first >= threshold, second >= threshold
    return int(np.triu(above_a != above_b, k=1).sum())


def nearest_centroid_groups(
    vectors: np.ndarray, threshold: float, order: Sequence[int] | None = None
) -> np.ndarray:
    """Labels from placing vectors one at a time by the upload-time rule, in ``order``.

    ``order`` lists row indexes in arrival order (default: row order). A label is the position of
    the cluster's founder in arrival order, renumbered ``0..k-1``.
    """
    unit = _unit_rows(vectors, np.float32)
    arrival = list(range(len(unit))) if order is None else list(order)
    if sorted(arrival) != list(range(len(unit))):
        raise ValueError('order must be a permutation of the row indexes')
    labels = np.full(len(unit), -1, dtype=np.int64)
    sums: list[np.ndarray] = []
    for row in arrival:
        best, best_sim = -1, -2.0
        if sums:
            centroids = np.stack([s / max(np.linalg.norm(s), EPS) for s in sums])
            sims = centroids @ unit[row]
            best = int(sims.argmax())
            best_sim = float(sims[best])
        if best_sim >= threshold:
            sums[best] = sums[best] + unit[row]
            labels[row] = best
        else:
            sums.append(unit[row].astype(np.float64))
            labels[row] = len(sums) - 1
    return labels
