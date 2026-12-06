"""The intermediate clustering stages of the v0.7.0 PyAnnote path, recomputed on the CPU.

The pipeline hands back turns and centroids only. The stages between the hooked embeddings and
the hard clusters are recomputed with the fork's own functions, exactly as ``VBxClustering
.__call__`` (pyannote.audio 4.0.5.dev18 ``pipelines/clustering.py``) runs them, which is how
speakrs' ``fixtures/pipeline_*.npy`` were made. Stage names match those fixtures.
"""

from __future__ import annotations

from typing import Any

import numpy as np


def clustering_stages(
    clustering: Any, embeddings: np.ndarray, binarized: Any, min_clusters: int, max_clusters: int
) -> dict[str, np.ndarray]:
    """``train_chunk_idx, train_speaker_idx, ahc_clusters, plda_features, plda_phi, vbx_gamma,
    vbx_pi, hard_clusters`` for one recording; ``clustering`` is ``pipeline.clustering``."""
    from pyannote.audio.utils.vbx import cluster_vbx
    from scipy.cluster.hierarchy import fcluster, linkage

    train, chunk_idx, speaker_idx = clustering.filter_embeddings(
        embeddings, segmentations=binarized
    )
    normed = train / np.linalg.norm(train, axis=1, keepdims=True)
    dendrogram = linkage(normed, method='centroid', metric='euclidean')
    ahc = fcluster(dendrogram, clustering.threshold, criterion='distance') - 1
    _, ahc = np.unique(ahc, return_inverse=True)
    features = clustering.plda(train)
    gamma, pi = cluster_vbx(
        ahc, features, clustering.plda.phi, Fa=clustering.Fa, Fb=clustering.Fb, maxIters=20
    )
    hard_clusters, _, _ = clustering(
        embeddings, segmentations=binarized, min_clusters=min_clusters, max_clusters=max_clusters
    )
    return {
        'train_chunk_idx': np.asarray(chunk_idx, dtype=np.int64),
        'train_speaker_idx': np.asarray(speaker_idx, dtype=np.int64),
        'ahc_clusters': np.asarray(ahc, dtype=np.int64),
        'plda_features': np.asarray(features, dtype=np.float64),
        'plda_phi': np.asarray(clustering.plda.phi, dtype=np.float64),
        'vbx_gamma': np.asarray(gamma, dtype=np.float64),
        'vbx_pi': np.asarray(pi, dtype=np.float64),
        'hard_clusters': np.asarray(hard_clusters, dtype=np.int32),
    }
