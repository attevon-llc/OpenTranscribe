"""Speaker-cluster quality against participant labels: B-cubed, purity, coverage, ARI, counts.

Used by ``scripts/bench/score_cluster_parity.py`` for the cross-file clustering rows of the Rust
clustering plan (X-3). Every item is one speaker vector (or one reference turn) carrying the
participant it belongs to (``gold``), the cluster a system put it in (``pred``) and a weight, the
speech seconds the vector stands for.

Definitions and sources:

* **B-cubed precision and recall** (Bagga and Baldwin 1998; Amigo, Gonzalo, Artiles, Verdejo,
  *A comparison of extrinsic clustering evaluation metrics based on formal constraints*,
  Information Retrieval 12 (2009) 461-486, section 4.5 and its Fig. 10): per item, precision is
  the share of its cluster that has its gold label (itself included), recall the share of its gold
  label that sits in its cluster; the score is the mean over items. F is the harmonic mean
  (alpha = 0.5). With a weight ``w`` per item every share is a share of weight and the mean is a
  weighted mean. That is the same number as the unweighted metric on a data set where each item is
  repeated ``w`` times (checked in the tests), so a speech-second weighting is the metric asked of
  a 10-minute speaker versus a 2-second one, not a new metric.
* **Purity and coverage** (pyannote.metrics ``DiarizationPurity`` / ``DiarizationCoverage``,
  https://pyannote.github.io/pyannote-metrics/reference.html): purity is the weight of each
  cluster's dominant gold label over the total weight; coverage swaps clusters and gold labels.
  Weighted by speech seconds, as pyannote weights by duration.
* **Adjusted Rand index** (Hubert and Arabie 1985; scikit-learn ``adjusted_rand_score``,
  https://scikit-learn.org/stable/modules/generated/sklearn.metrics.adjusted_rand_score.html):
  chance-corrected pair agreement, 1.0 for identical partitions and about 0 for random ones.
  Unweighted: scikit-learn takes no sample weights.
* **Counts**: clusters against participants, and the share of clusters holding a single item.
  ``over_merged_clusters`` is the number of clusters holding more than one participant (a
  wrong merge a user must split); ``over_split_participants`` the number of participants whose
  items sit in more than one cluster (a missed merge). Both are plain counts over all items.

Metric names (``scripts/bench/parity/report.py`` units: fractions in [0, 1], ``n`` the denominator):
``bcubed_{precision,recall,f1}`` (items), ``bcubed_{precision,recall,f1}_speech`` (speech
seconds), ``purity``, ``coverage``, ``ari``, ``n_clusters``, ``n_participants``,
``cluster_count_ratio`` (clusters per participant), ``singleton_rate``, ``over_merged_clusters``
and ``over_split_participants``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from parity import report

Metrics = dict[str, dict[str, float | int | None]]


@dataclass(frozen=True, slots=True)
class BCubed:
    """Per-item B-cubed precision and recall, in item order, and the weights they use."""

    precision: np.ndarray
    recall: np.ndarray
    weight: np.ndarray

    def means(self, mask: np.ndarray | None = None) -> tuple[float, float] | None:
        """Weighted mean ``(precision, recall)`` over the items in ``mask``; ``None`` at zero weight."""
        w = self.weight if mask is None else np.where(mask, self.weight, 0.0)
        total = float(w.sum())
        if total <= 0.0:
            return None
        return float(w @ self.precision) / total, float(w @ self.recall) / total


def f_measure(precision: float | None, recall: float | None) -> float | None:
    """Harmonic mean (Amigo et al. 2009, alpha = 0.5); 0 when both parts are 0."""
    if precision is None or recall is None:
        return None
    if precision + recall == 0.0:
        return 0.0
    return 2.0 * precision * recall / (precision + recall)


def _codes(labels: Sequence[Any] | np.ndarray) -> np.ndarray:
    return np.unique(np.asarray(labels, dtype=object).astype(str), return_inverse=True)[1]


def _contingency(
    gold: np.ndarray, pred: np.ndarray, weight: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """``(table[cluster, gold], gold codes, cluster codes)`` of summed weights."""
    g, c = _codes(gold), _codes(pred)
    table = np.zeros((int(c.max()) + 1, int(g.max()) + 1))
    np.add.at(table, (c, g), weight)
    return table, g, c


def _weights(count: int, weight: Sequence[float] | None) -> np.ndarray:
    if weight is None:
        return np.ones(count)
    w = np.asarray(weight, dtype=np.float64)
    if w.shape != (count,) or not np.all(np.isfinite(w)) or np.any(w < 0):
        raise ValueError('weights must be one finite, non-negative number per item')
    return w


def bcubed(
    gold: Sequence[Any], pred: Sequence[Any], weight: Sequence[float] | None = None
) -> BCubed:
    """Per-item B-cubed precision and recall (a zero-weight cluster scores 0 for its items)."""
    if len(gold) != len(pred):
        raise ValueError(f'{len(gold)} gold labels but {len(pred)} cluster labels')
    if len(gold) == 0:
        raise ValueError('no items to score')
    w = _weights(len(gold), weight)
    table, g, c = _contingency(np.asarray(gold), np.asarray(pred), w)
    same = table[c, g]
    cluster_mass = table.sum(axis=1)[c]
    gold_mass = table.sum(axis=0)[g]
    with np.errstate(divide='ignore', invalid='ignore'):
        precision = np.where(cluster_mass > 0, same / cluster_mass, 0.0)
        recall = np.where(gold_mass > 0, same / gold_mass, 0.0)
    return BCubed(precision, recall, w)


def purity_coverage(
    gold: Sequence[Any], pred: Sequence[Any], weight: Sequence[float] | None = None
) -> tuple[float, float] | None:
    """``(purity, coverage)``; ``None`` when the total weight is 0."""
    w = _weights(len(gold), weight)
    total = float(w.sum())
    if total <= 0.0:
        return None
    table, _, _ = _contingency(np.asarray(gold), np.asarray(pred), w)
    return float(table.max(axis=1).sum()) / total, float(table.max(axis=0).sum()) / total


def adjusted_rand(gold: Sequence[Any], pred: Sequence[Any]) -> float:
    """Return the adjusted Rand index between the gold and predicted labelings."""
    from sklearn.metrics import adjusted_rand_score

    return float(adjusted_rand_score(_codes(gold), _codes(pred)))


def _bcubed_metrics(bc: BCubed, suffix: str, n: float, mask: np.ndarray | None) -> Metrics:
    means = bc.means(mask)
    p, r = means if means else (None, None)
    return {
        f'bcubed_precision{suffix}': report.metric(p, n),
        f'bcubed_recall{suffix}': report.metric(r, n),
        f'bcubed_f1{suffix}': report.metric(f_measure(p, r), n),
    }


def summarize(
    gold: Sequence[Any],
    pred: Sequence[Any],
    speech_s: Sequence[float],
    mask: np.ndarray | None = None,
) -> Metrics:
    """Every cluster metric for one partition of ``gold`` items.

    ``mask`` (a boolean per item) restricts the B-cubed means to a subset, which is how a
    recording is scored inside a partition that spans several recordings: each item keeps the
    precision and recall it has against the *whole* clustering. Only the B-cubed metrics are
    reported then; purity, coverage and ARI do not decompose over items.
    """
    count = len(gold)
    items = count if mask is None else int(mask.sum())
    seconds = float(np.asarray(speech_s, dtype=np.float64).sum())
    if mask is not None:
        seconds = float(np.asarray(speech_s, dtype=np.float64)[mask].sum())
    out = _bcubed_metrics(bcubed(gold, pred), '', items, mask)
    out.update(_bcubed_metrics(bcubed(gold, pred, speech_s), '_speech', seconds, mask))
    if mask is not None:
        return out
    pc = purity_coverage(gold, pred, speech_s)
    out['purity'] = report.metric(pc[0] if pc else None, seconds)
    out['coverage'] = report.metric(pc[1] if pc else None, seconds)
    out['ari'] = report.metric(adjusted_rand(gold, pred), count)
    table, _, _ = _contingency(np.asarray(gold), np.asarray(pred), np.ones(count))
    clusters, participants = table.shape
    sizes = table.sum(axis=1)
    out['n_clusters'] = report.metric(float(clusters), count)
    out['n_participants'] = report.metric(float(participants), count)
    out['cluster_count_ratio'] = report.metric(clusters / participants, participants)
    out['singleton_rate'] = report.metric(float((sizes == 1).sum()) / clusters, clusters)
    present = table > 0
    out['over_merged_clusters'] = report.metric(float((present.sum(axis=1) > 1).sum()), clusters)
    out['over_split_participants'] = report.metric(
        float((present.sum(axis=0) > 1).sum()), participants
    )
    return out
