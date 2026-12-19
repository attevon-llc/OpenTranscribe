"""Centroid-linkage AHC at a chosen float width, and the two ways to cut its dendrogram.

The diarization clusterings differ in exactly two details that the plan (A.3.3, rows W-4 and W-5)
wants measured on stored rows:

* **Float width.** scipy's ``linkage`` computes in float64; speakrs runs ``kodama`` in float32.
  scipy converts any input to float64, so a float32 run needs its own loop: :func:`centroid_linkage`
  restates the Lance-Williams centroid update on squared distances exactly as ``kodama`` 0.3.0
  does (``method::centroid`` in ``src/method.rs``: squares the matrix, updates
  ``(na*d_ax + nb*d_bx)/n - na*nb*d_ab/n**2``, takes the square root of the heights at the end),
  in the dtype asked for. Run in float64 it agrees with ``scipy.cluster.hierarchy.linkage``
  (the tests hold that), so a float32 difference is the width and not the restatement.
* **Flat cut.** scipy's ``fcluster(criterion="distance")`` cuts a cluster where the *largest*
  merge height in its subtree is at most ``t``; speakrs (``src/clustering/ahc.rs``
  ``assign_flat_labels``) walks from the root and labels a whole subtree once *that node's own*
  height is at most ``t``. The two agree on monotone dendrograms and can differ under centroid
  linkage's inversions. :func:`flat_cut` offers both.

Docs: https://docs.scipy.org/doc/scipy/reference/generated/scipy.cluster.hierarchy.linkage.html,
https://docs.scipy.org/doc/scipy/reference/generated/scipy.cluster.hierarchy.fcluster.html and
Mullner, *Modern hierarchical, agglomerative clustering algorithms* (arXiv:1109.2378).
"""

from __future__ import annotations

import numpy as np
from scipy.cluster.hierarchy import fcluster
from scipy.spatial.distance import squareform

RULES = ('scipy', 'root-height')
DTYPES: dict[str, type[np.floating]] = {'f32': np.float32, 'f64': np.float64}


def centroid_linkage(condensed: np.ndarray, dtype: type[np.floating]) -> np.ndarray:
    """Centroid-linkage dendrogram of a condensed Euclidean distance vector, in ``dtype``.

    Returns the scipy layout: ``(n - 1, 4)`` float64 rows ``[a, b, height, size]`` where merge ``i``
    creates node ``n + i``. Heights are ``sqrt(max(d2, 0))``: float rounding can leave a merge of
    coincident points a hair below zero.
    """
    dist = squareform(np.asarray(condensed, dtype=dtype), checks=False)
    n = dist.shape[0]
    if n < 2:
        return np.zeros((0, 4))
    d2 = dist * dist
    np.fill_diagonal(d2, np.inf)
    size = np.ones(n, dtype=dtype)
    node = np.arange(n)
    alive = np.ones(n, dtype=bool)
    nearest = d2.argmin(axis=1)
    nearest_d = d2[np.arange(n), nearest]
    steps = np.zeros((n - 1, 4))
    for step in range(n - 1):
        a = int(nearest_d.argmin())
        b = int(nearest[a])
        height2 = d2[a, b]
        total = size[a] + size[b]
        merged = (size[a] * d2[a] + size[b] * d2[b]) / total - size[a] * size[b] * height2 / (
            total * total
        )
        merged = merged.astype(dtype, copy=False)
        merged[~alive] = np.inf
        merged[[a, b]] = np.inf
        d2[a, :] = merged
        d2[:, a] = merged
        d2[b, :] = np.inf
        d2[:, b] = np.inf
        alive[b] = False
        steps[step] = (node[a], node[b], float(np.sqrt(max(height2, 0.0))), float(total))
        size[a] = total
        node[a] = n + step
        nearest_d[b] = np.inf
        live = np.flatnonzero(alive)
        stale = live[(nearest[live] == a) | (nearest[live] == b)]
        stale = stale[stale != a]
        if stale.size:
            nearest[stale] = d2[stale].argmin(axis=1)
            nearest_d[stale] = d2[stale, nearest[stale]]
        closer = live[(merged[live] < nearest_d[live]) & (live != a)]
        nearest[closer] = a
        nearest_d[closer] = merged[closer]
        nearest[a] = int(merged.argmin())
        nearest_d[a] = merged[nearest[a]]
    return steps


def _root_height_labels(dendrogram: np.ndarray, threshold: float) -> np.ndarray:
    n = dendrogram.shape[0] + 1
    heights = dendrogram[:, 2].astype(np.float32)
    limit = np.float32(threshold)
    labels = np.full(n, -1, dtype=np.int64)
    next_label = 0
    stack = [2 * n - 2]
    while stack:
        top = stack.pop()
        if top < n:
            labels[top] = next_label
            next_label += 1
        elif heights[top - n] <= limit:
            members, pending = [], [top]
            while pending:
                cur = pending.pop()
                if cur < n:
                    members.append(cur)
                else:
                    pending.extend((int(dendrogram[cur - n, 0]), int(dendrogram[cur - n, 1])))
            labels[members] = next_label
            next_label += 1
        else:
            row = dendrogram[top - n]
            stack.extend((int(row[1]), int(row[0])))
    return labels


def flat_cut(dendrogram: np.ndarray, threshold: float, rule: str) -> np.ndarray:
    """Flat cluster labels, ``0..k-1`` and contiguous, of a scipy-layout dendrogram."""
    n = dendrogram.shape[0] + 1
    if n == 1:
        return np.zeros(1, dtype=np.int64)
    if rule == 'scipy':
        raw = fcluster(dendrogram, threshold, criterion='distance') - 1
    elif rule == 'root-height':
        raw = _root_height_labels(dendrogram, threshold)
    else:
        raise ValueError(f'unknown flat-cut rule {rule!r}; expected one of {RULES}')
    return np.unique(raw, return_inverse=True)[1].astype(np.int64)
