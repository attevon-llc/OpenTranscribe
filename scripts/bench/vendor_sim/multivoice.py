"""The multi-voice check (plan section 5.6): is one vendor participant really several people?

From a participant's probe vectors (unit rows, one window each) three statistics:

* ``spread``    1 minus the mean pairwise cosine;
* ``min_pair``  the smallest pairwise cosine;
* ``gap``       after a 2-means split, the mean within-cluster cosine minus the mean between-cluster
  cosine (``sklearn.cluster.KMeans`` on the unit vectors, a fixed seed).

and the voiceprint item's own ``quality`` (the engine's mean pairwise cosine of its windows). A
participant with fewer than ``MIN_PROBES`` probes "cannot be told": it has no statistics, is left
out of the ROC and is treated as flagged by ``vendor_turns_checked``. The ROC is
``sklearn.metrics.roc_curve`` (docs: scikit-learn 1.9, ``roc_curve``: ``score >= threshold`` is
positive, ``thresholds[0]`` is infinity). The rule is the statistic and threshold with the best
true-positive rate at no more than ``FPR_CAP`` false triggers, set midway between the lowest flagged
score and the next one below it; ``cross_validate`` picks the
threshold on the other recordings and applies it to each held-out one, so the reported rate is not
fitted on the data it is read from.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TypedDict

import numpy as np
from sklearn.cluster import KMeans
from sklearn.metrics import auc, roc_curve

MIN_PROBES = 4
FPR_CAP = 0.05
KMEANS_SEED = 0
# +1: a larger value is more suspicious; -1: a smaller one is
SIGN = {'spread': 1.0, 'min_pair': -1.0, 'gap': 1.0, 'quality': -1.0}
STATS = tuple(SIGN)


@dataclass(frozen=True, slots=True)
class Sample:
    """One participant of one recording under one recipe."""

    recording: str
    participant: str
    multi: bool  # truth: more than one voice behind the device
    stats: dict[str, float] | None  # None: too few probes to tell
    quality: float | None = None

    def value(self, stat: str) -> float | None:
        """Return the named statistic, reading ``quality`` from the sample itself."""
        if stat == 'quality':
            return self.quality
        return None if self.stats is None else self.stats[stat]


@dataclass(frozen=True, slots=True)
class Rule:
    """A threshold rule on one statistic that flags a multi-voice device."""

    stat: str
    score_threshold: float  # on ``SIGN[stat] * value``

    @property
    def threshold(self) -> float:
        """Return the threshold on the raw statistic value, undoing the score sign."""
        return SIGN[self.stat] * self.score_threshold


def probe_stats(vectors: np.ndarray) -> dict[str, float] | None:
    """The three statistics of ``vectors`` (unit rows), or ``None`` under ``MIN_PROBES`` rows."""
    x = np.asarray(vectors, dtype=np.float64)
    n = x.shape[0]
    if n < MIN_PROBES:
        return None
    cos = x @ x.T
    upper = np.triu_indices(n, k=1)
    pair = cos[upper]
    labels = KMeans(n_clusters=2, n_init=10, random_state=KMEANS_SEED).fit_predict(x)
    same = (labels[:, None] == labels[None, :])[upper]
    gap = float(pair[same].mean() - pair[~same].mean()) if same.any() and (~same).any() else 0.0
    return {'spread': float(1.0 - pair.mean()), 'min_pair': float(pair.min()), 'gap': gap}


def flagged(sample: Sample, rule: Rule | None) -> bool:
    """The check's verdict; a participant that cannot be told is flagged, no rule flags nothing."""
    if rule is None:
        return False
    value = sample.value(rule.stat)
    if value is None:
        return rule.stat != 'quality'
    return SIGN[rule.stat] * value >= rule.score_threshold


def _decidable(samples: Sequence[Sample], stat: str) -> list[Sample]:
    return [s for s in samples if s.value(stat) is not None]


class RocCurve(TypedDict):
    """The ROC points of one statistic and its area."""

    auc: float
    fpr: list[float]
    tpr: list[float]
    score_thresholds: list[float]


def roc(samples: Sequence[Sample], stat: str) -> RocCurve | None:
    """The ROC of ``stat`` over the decidable samples, or ``None`` without both classes."""
    rows = _decidable(samples, stat)
    truth = np.array([s.multi for s in rows], dtype=int)
    if len(set(truth.tolist())) < 2:
        return None
    scores = np.array([SIGN[stat] * float(s.value(stat) or 0.0) for s in rows])
    fpr, tpr, thr = roc_curve(truth, scores, pos_label=1, drop_intermediate=False)
    return {
        'auc': float(auc(fpr, tpr)),
        'fpr': [float(v) for v in fpr],
        'tpr': [float(v) for v in tpr],
        'score_thresholds': [float(v) for v in thr],
    }


def choose_rule(samples: Sequence[Sample], stat: str, fpr_cap: float = FPR_CAP) -> Rule | None:
    """The threshold of ``stat`` with the highest true-positive rate at most ``fpr_cap`` false triggers."""
    curve = roc(samples, stat)
    if curve is None:
        return None
    fpr, tpr, thr = (np.asarray(curve[k]) for k in ('fpr', 'tpr', 'score_thresholds'))
    ok = np.flatnonzero(fpr <= fpr_cap + 1e-12)
    best = ok[int(np.argmax(tpr[ok]))]  # first index at the best rate: the highest threshold
    if not math.isfinite(thr[best]):
        return None
    # midway to the next lower score, so a held-out value just under the lowest flagged one is still caught
    below = thr[best + 1] if best + 1 < len(thr) else thr[best]
    return Rule(stat, float((thr[best] + below) / 2))


def evaluate(samples: Sequence[Sample], rule: Rule | None) -> dict[str, float | int | None]:
    """Rates of ``rule`` over the decidable samples; those that cannot be told are only counted."""
    stat = rule.stat if rule else STATS[0]
    rows = _decidable(samples, stat)
    pos = [s for s in rows if s.multi]
    neg = [s for s in rows if not s.multi]
    hit = sum(flagged(s, rule) for s in pos)
    false = sum(flagged(s, rule) for s in neg)
    return {
        'tpr': hit / len(pos) if pos else None,
        'fpr': false / len(neg) if neg else None,
        'n_pos': len(pos),
        'n_neg': len(neg),
        'cannot_tell_pos': sum(s.multi for s in samples if s.value(stat) is None),
        'cannot_tell_neg': sum(not s.multi for s in samples if s.value(stat) is None),
    }


def cross_validate(
    samples: Sequence[Sample], stat: str, fpr_cap: float = FPR_CAP
) -> dict[str, float | int | None]:
    """Leave-one-recording-out: choose on the others, apply to the one held out, pool the counts."""
    hit = false = n_pos = n_neg = 0
    for held in sorted({s.recording for s in samples}):
        rest = [s for s in samples if s.recording != held]
        mine = _decidable([s for s in samples if s.recording == held], stat)
        rule = choose_rule(rest, stat, fpr_cap)
        for s in mine:
            n_pos += s.multi
            n_neg += not s.multi
            if flagged(s, rule):
                hit += s.multi
                false += not s.multi
    return {
        'tpr': hit / n_pos if n_pos else None,
        'fpr': false / n_neg if n_neg else None,
        'n_pos': n_pos,
        'n_neg': n_neg,
    }
