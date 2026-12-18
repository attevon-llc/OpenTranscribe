"""Statistics of the paper (plan section 5.4): bootstrap CIs, equivalence, permutation tests, Holm.

Libraries (docs read for the pinned scipy 1.18): ``scipy.stats.bootstrap`` (BCa, ``paired=True``,
vectorized statistic with ``axis``) for accuracy CIs, ``scipy.stats.permutation_test``
(``permutation_type='samples'``) for the paired test behind a "better" claim. The hierarchical
speed bootstrap (recordings, then passes inside a recording) is not a scipy feature, so it is a
small numpy resampling loop. Holm's step-down adjustment is not in scipy (``false_discovery_control``
is Benjamini-Hochberg only) and statsmodels is not a dependency of this repo, so it is a few lines
here, tested against a hand-worked case.

Unit of independence: the recording. Accuracy statistics are pooled ratios of sums
(errors / reference size), never means of per-recording rates.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass

import numpy as np
from scipy import stats

DEFAULT_RESAMPLES = 10_000
DEFAULT_SEED = 20261206
STATS_SCHEMA = 'ot-paper-stats/v1'


@dataclass(frozen=True, slots=True)
class Interval:
    """A confidence interval; ``low``/``high`` are ``None`` when it cannot be estimated."""

    low: float | None
    high: float | None
    confidence: float
    method: str


def _ratio_of_sums(num: np.ndarray, den: np.ndarray, axis: int = -1) -> np.ndarray:
    return np.asarray(num.sum(axis=axis) / den.sum(axis=axis))


def _degenerate(values: Sequence[float]) -> bool:
    return len(set(values)) < 2


def pooled_ratio(num: Sequence[float], den: Sequence[float]) -> float | None:
    """Sum of numerators over sum of denominators; ``None`` when the denominator is zero."""
    total = float(sum(den))
    return float(sum(num)) / total if total else None


def ratio_ci(
    num: Sequence[float],
    den: Sequence[float],
    *,
    confidence: float = 0.95,
    n_resamples: int = DEFAULT_RESAMPLES,
    seed: int = DEFAULT_SEED,
) -> Interval:
    """BCa bootstrap CI of the pooled ratio, resampling recordings (``paired=True`` rows).

    Fewer than 3 recordings, or a ratio that is the same in every resample, cannot give a
    meaningful interval and returns ``None`` bounds with method ``n/a`` (a stated limit, not a
    made-up interval).
    """
    n = len(num)
    if n != len(den):
        raise ValueError('num and den must have one entry per recording')
    if n < 3 or _degenerate([a / b for a, b in zip(num, den, strict=True) if b]):
        return Interval(None, None, confidence, 'n/a')
    res = stats.bootstrap(
        (np.asarray(num, float), np.asarray(den, float)),
        _ratio_of_sums,
        paired=True,
        vectorized=True,
        confidence_level=confidence,
        n_resamples=n_resamples,
        method='BCa',
        rng=np.random.default_rng(seed),
    )
    ci = res.confidence_interval
    return Interval(float(ci.low), float(ci.high), confidence, 'bootstrap-BCa')


def _difference(
    na: np.ndarray, da: np.ndarray, nb: np.ndarray, db: np.ndarray, axis: int = -1
) -> np.ndarray:
    return np.asarray(_ratio_of_sums(na, da, axis) - _ratio_of_sums(nb, db, axis))


def difference_ci(
    a: tuple[Sequence[float], Sequence[float]],
    b: tuple[Sequence[float], Sequence[float]],
    *,
    confidence: float = 0.95,
    n_resamples: int = DEFAULT_RESAMPLES,
    seed: int = DEFAULT_SEED,
) -> tuple[float | None, Interval]:
    """Paired difference ``a - b`` of pooled ratios and its BCa CI (same recordings resampled)."""
    (na, da), (nb, db) = a, b
    if not (len(na) == len(da) == len(nb) == len(db)):
        raise ValueError('both systems need one (numerator, denominator) per recording')
    point_a, point_b = pooled_ratio(na, da), pooled_ratio(nb, db)
    point = None if point_a is None or point_b is None else point_a - point_b
    diffs = [x / y - u / v for x, y, u, v in zip(na, da, nb, db, strict=True) if y and v]
    if len(na) < 3 or _degenerate(diffs):
        return point, Interval(None, None, confidence, 'n/a')
    res = stats.bootstrap(
        tuple(np.asarray(x, float) for x in (na, da, nb, db)),
        _difference,
        paired=True,
        vectorized=True,
        confidence_level=confidence,
        n_resamples=n_resamples,
        method='BCa',
        rng=np.random.default_rng(seed),
    )
    ci = res.confidence_interval
    return point, Interval(float(ci.low), float(ci.high), confidence, 'bootstrap-BCa')


@dataclass(frozen=True, slots=True)
class Equivalence:
    """TOST at alpha = 0.05 as the 90 % paired-bootstrap CI against (-margin, +margin)."""

    margin: float
    ci90: Interval
    equivalent: bool | None
    better_ci95: bool | None
    better: bool = False


def equivalence(
    a: tuple[Sequence[float], Sequence[float]],
    b: tuple[Sequence[float], Sequence[float]],
    margin: float,
    *,
    lower_is_better: bool = True,
    n_resamples: int = DEFAULT_RESAMPLES,
    seed: int = DEFAULT_SEED,
) -> Equivalence:
    """Is ``a - b`` inside ``(-margin, margin)``? ``equivalent`` is ``None`` when no CI exists.

    ``better_ci95`` says the 95 % CI lies wholly on the good side of zero; the claim "better"
    additionally needs a Holm-adjusted permutation p below 0.05 (decided by the caller, which owns
    the claim family), so ``better`` stays ``False`` here.
    """
    _, ci90 = difference_ci(a, b, confidence=0.90, n_resamples=n_resamples, seed=seed)
    _, ci95 = difference_ci(a, b, confidence=0.95, n_resamples=n_resamples, seed=seed)
    equivalent = (
        None
        if ci90.low is None or ci90.high is None
        else (-margin < ci90.low and ci90.high < margin)
    )
    if ci95.low is None or ci95.high is None:
        better_ci95 = None
    else:
        better_ci95 = ci95.high < 0 if lower_is_better else ci95.low > 0
    return Equivalence(margin, ci90, equivalent, better_ci95)


def paired_permutation_p(
    errors_a: Sequence[float],
    errors_b: Sequence[float],
    reference_total: float,
    *,
    alternative: str = 'two-sided',
    n_resamples: int = DEFAULT_RESAMPLES,
    seed: int = DEFAULT_SEED,
) -> float:
    """Paired permutation test on per-recording error counts (labels swapped within a pair).

    The statistic is the difference of total errors over ``reference_total``; with at most 12
    recordings scipy enumerates all 2**n swaps (exact test), otherwise it samples.
    """
    if len(errors_a) != len(errors_b):
        raise ValueError('one error count per recording for each system')
    res = stats.permutation_test(
        (np.asarray(errors_a, float), np.asarray(errors_b, float)),
        lambda x, y, axis: (x.sum(axis=axis) - y.sum(axis=axis)) / reference_total,
        permutation_type='samples',
        alternative=alternative,
        n_resamples=n_resamples,
        rng=np.random.default_rng(seed),
    )
    return float(res.pvalue)


def holm_adjust(pvalues: Mapping[str, float]) -> dict[str, float]:
    """Holm (1979) step-down adjusted p-values for a family of claims, capped at 1."""
    ordered = sorted(pvalues.items(), key=lambda kv: kv[1])
    m = len(ordered)
    adjusted: dict[str, float] = {}
    running = 0.0
    for rank, (name, p) in enumerate(ordered):
        running = max(running, min(1.0, (m - rank) * p))
        adjusted[name] = running
    return {name: adjusted[name] for name in pvalues}


def _hier_resample(
    x: np.ndarray, y: np.ndarray, rng: np.random.Generator, n_resamples: int
) -> np.ndarray:
    """Pooled-ratio ``sum(x) / sum(y)`` per resample: recordings first, then passes within each.

    ``x`` and ``y`` are ``(recordings, passes)`` wall times of two systems on the same recordings.
    """
    n_rec = x.shape[0]
    rec = rng.integers(0, n_rec, size=(n_resamples, n_rec))
    out = np.empty(n_resamples)
    for k in range(n_resamples):
        rows = rec[k]
        px = rng.integers(0, x.shape[1], size=(n_rec, x.shape[1]))
        py = rng.integers(0, y.shape[1], size=(n_rec, y.shape[1]))
        sx = np.take_along_axis(x[rows], px, axis=1).mean(axis=1).sum()
        sy = np.take_along_axis(y[rows], py, axis=1).mean(axis=1).sum()
        out[k] = sx / sy
    return out


@dataclass(frozen=True, slots=True)
class SpeedRatio:
    """Wall time of system X over system Y (a value above 1 means Y is faster)."""

    ratio: float
    geometric_mean_ratio: float
    ci95_two_sided: Interval
    lower_bound_one_sided_95: float | None
    n_recordings: int
    n_passes_x: int
    n_passes_y: int
    resamples: int
    seed: int


def speed_ratio(
    wall_x: Sequence[Sequence[float]],
    wall_y: Sequence[Sequence[float]],
    *,
    n_resamples: int = DEFAULT_RESAMPLES,
    seed: int = DEFAULT_SEED,
) -> SpeedRatio:
    """Pooled wall-time ratio X/Y with a hierarchical bootstrap and its one-sided 95 % bound.

    ``wall_x[i]`` are the timed-pass wall seconds of recording ``i`` for system X (the same
    recording order for Y). Each system needs a rectangular grid (every recording the same number of
    passes). The one-sided bound is the 5th percentile of the resampled ratio, the bar H1 tests
    against 1.0.
    """
    x = np.asarray(wall_x, float)
    y = np.asarray(wall_y, float)
    if x.ndim != 2 or y.ndim != 2 or x.shape[0] != y.shape[0]:
        raise ValueError('wall times must be (recordings, passes) grids over the same recordings')
    per_rec = x.mean(axis=1) / y.mean(axis=1)
    point = float(x.mean(axis=1).sum() / y.mean(axis=1).sum())
    geo = float(np.exp(np.log(per_rec).mean()))
    if x.shape[0] < 2:
        return SpeedRatio(
            point,
            geo,
            Interval(None, None, 0.95, 'n/a'),
            None,
            x.shape[0],
            x.shape[1],
            y.shape[1],
            0,
            seed,
        )
    draws = _hier_resample(x, y, np.random.default_rng(seed), n_resamples)
    lo, hi = np.percentile(draws, [2.5, 97.5])
    return SpeedRatio(
        point,
        geo,
        Interval(float(lo), float(hi), 0.95, 'bootstrap-hierarchical-percentile'),
        float(np.percentile(draws, 5)),
        x.shape[0],
        x.shape[1],
        y.shape[1],
        n_resamples,
        seed,
    )


def coefficient_of_variation(values: Sequence[float]) -> float | None:
    """Sample standard deviation over the mean (Kalibera and Jones 2013 report it per level)."""
    if len(values) < 2:
        return None
    mean = float(np.mean(values))
    return float(np.std(values, ddof=1)) / mean if mean else None


def identity_rate(hashes_by_recording: Mapping[str, Sequence[str]]) -> float | None:
    """Share of (recording, pass-pair) with equal result hashes; ``None`` without any pair."""
    pairs = equal = 0
    for hashes in hashes_by_recording.values():
        n = len(hashes)
        for i in range(n):
            for j in range(i + 1, n):
                pairs += 1
                equal += hashes[i] == hashes[j]
    return equal / pairs if pairs else None


def interval_dict(interval: Interval) -> dict[str, object]:
    """An ``Interval`` as plain JSON values."""
    return {
        k: (None if isinstance(v, float) and math.isnan(v) else v)
        for k, v in asdict(interval).items()
    }
