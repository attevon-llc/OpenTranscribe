"""The head: a logistic regression on the L2-normalised voiceprint, Platt-scaled, in float32.

``z = w . v + b``, ``p_male = sigmoid(a z + c)``, label the larger side, ``confidence = max(p, 1-p)``.
Weights are stored (and scored) as float32 so what is evaluated is exactly what ships; the maths
runs in float64. Scikit-learn does the fitting: ``LogisticRegression`` (L2, lbfgs), ``GroupKFold``
for ``C``, and Platt's sigmoid for calibration (user guide 1.16.1, "sigmoid" is Platt scaling,
recommended for small calibration sets; isotonic needs about 1,000 samples).
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import cast

import numpy as np
from safetensors import safe_open
from safetensors.numpy import save_file
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import log_loss
from sklearn.model_selection import GroupKFold

DIM = 256
NORM_TOLERANCE = 1e-3
HEAD_SCHEMA = 'ot-gender-head/v1'
C_GRID = (0.01, 0.1, 1.0, 10.0)
CV_FOLDS = 5


class FingerprintError(ValueError):
    """A vector or a head names another embedding space than the one it was trained for."""


class VectorError(ValueError):
    """A vector is not 256-d or not L2-normalised."""


@dataclass(frozen=True, slots=True)
class Fingerprint:
    """Which embedding space a head is valid for (plan section 4.3; weights are not compared)."""

    embedding_model: str
    model_revision: str
    dim: int = DIM
    normalisation: str = 'l2'

    def canonical(self) -> str:
        """Return the fingerprint as a stable, key-sorted JSON string."""
        return json.dumps(self.as_dict(), sort_keys=True)

    def as_dict(self) -> dict[str, str | int]:
        """Return the fingerprint fields as a plain dict."""
        return asdict(self)


def sigmoid(x: np.ndarray | float) -> np.ndarray:
    """Return the logistic function of ``x`` computed in float64."""
    return 1.0 / (1.0 + np.exp(-np.asarray(x, dtype=np.float64)))


def check_vectors(x: np.ndarray) -> np.ndarray:
    """``x`` as float64 ``[n, 256]``; a wrong width or a norm outside 1 +- 1e-3 is an error."""
    arr = np.atleast_2d(np.asarray(x, dtype=np.float64))
    if arr.shape[1] != DIM:
        raise VectorError(f'expected {DIM}-d vectors, got {arr.shape[1]}')
    norms = np.linalg.norm(arr, axis=1)
    if not np.all(np.abs(norms - 1.0) <= NORM_TOLERANCE):
        raise VectorError(f'vectors must be L2-normalised (norm 1 +- {NORM_TOLERANCE})')
    return arr


@dataclass(frozen=True, slots=True)
class GenderHead:
    """A fitted, calibrated head. ``abstain_below_s``: no label under that much speech."""

    w: np.ndarray  # float32 [256]
    b: np.ndarray  # float32 [1]
    a: np.ndarray  # float32 [1]
    c: np.ndarray  # float32 [1]
    fingerprint: Fingerprint
    abstain_below_s: float = 0.0

    @classmethod
    def from_fit(
        cls,
        w: np.ndarray,
        b: float,
        a: float,
        c: float,
        fingerprint: Fingerprint,
        abstain_below_s: float = 0.0,
    ) -> GenderHead:
        """Build a head from fitted weights, calibration terms and the embedding-space fingerprint."""
        f32 = np.float32
        return cls(
            np.asarray(w, dtype=f32).reshape(DIM),
            np.asarray([b], dtype=f32),
            np.asarray([a], dtype=f32),
            np.asarray([c], dtype=f32),
            fingerprint,
            abstain_below_s,
        )

    def logit(self, x: np.ndarray) -> np.ndarray:
        """``z`` for each vector (float64 arithmetic on the float32 weights)."""
        return check_vectors(x) @ self.w.astype(np.float64) + float(self.b[0])

    def p_male_from_logit(self, z: np.ndarray) -> np.ndarray:
        """Return the calibrated probability of male for raw logits ``z``."""
        return sigmoid(float(self.a[0]) * np.asarray(z, dtype=np.float64) + float(self.c[0]))

    def p_male(self, x: np.ndarray, fingerprint: Fingerprint) -> np.ndarray:
        """Probability of male per vector; refuses vectors of another embedding space (G-9)."""
        if fingerprint != self.fingerprint:
            raise FingerprintError(
                f'head is valid for {self.fingerprint.as_dict()}, vector is {fingerprint.as_dict()}'
            )
        return self.p_male_from_logit(self.logit(x))

    def classify(
        self, x: np.ndarray, fingerprint: Fingerprint, speech_s: float | None = None
    ) -> tuple[str | None, float]:
        """``(label, confidence)`` for one vector: ``'M'``/``'F'``, or ``None`` below the abstain bar."""
        p = float(self.p_male(x, fingerprint)[0])
        conf = max(p, 1.0 - p)
        if speech_s is not None and speech_s < self.abstain_below_s:
            return None, conf
        return ('M' if p >= 0.5 else 'F'), conf


def save_head(head: GenderHead, path: Path) -> None:
    """Write the head as safetensors (header metadata names the schema and the fingerprint)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    save_file(
        {'w': head.w, 'b': head.b, 'a': head.a, 'c': head.c},
        str(path),
        metadata={
            'schema': HEAD_SCHEMA,
            'fingerprint': head.fingerprint.canonical(),
            'abstain_below_s': repr(head.abstain_below_s),
        },
    )


def load_head(path: Path) -> GenderHead:
    """Load a head from a safetensors file, checking its schema and fingerprint metadata."""
    with safe_open(str(path), framework='np') as fh:
        meta = dict(fh.metadata() or {})
        names = fh.keys()
        tensors = {name: fh.get_tensor(name) for name in names}
    if meta.get('schema') != HEAD_SCHEMA:
        raise FingerprintError(f'{path}: schema {meta.get("schema")!r}, expected {HEAD_SCHEMA!r}')
    fp = Fingerprint(**json.loads(meta['fingerprint']))
    return GenderHead(
        tensors['w'], tensors['b'], tensors['a'], tensors['c'], fp, float(meta['abstain_below_s'])
    )


def participant_weights(participants: Sequence[str], is_male: np.ndarray) -> np.ndarray:
    """Row weights: each participant totals the same, each class totals the same, mean 1.

    Replaces ``class_weight="balanced"`` plus ``1 / turn count``: scikit-learn derives balanced
    class weights from row counts, which a participant with many turns would dominate.
    """
    y = np.asarray(is_male, dtype=bool)
    pids = np.asarray(participants)
    rows_of = {p: int((pids == p).sum()) for p in set(participants)}
    cls_of = {p: bool(y[pids == p][0]) for p in rows_of}
    n_cls = {True: sum(v for v in cls_of.values()), False: sum(not v for v in cls_of.values())}
    weights = np.array(
        [0.5 / n_cls[cls_of[p]] / rows_of[p] for p in participants], dtype=np.float64
    )
    return cast(np.ndarray, weights * (len(weights) / weights.sum()))


def fit_linear(
    x: np.ndarray, is_male: np.ndarray, weights: np.ndarray, c_value: float
) -> tuple[np.ndarray, float]:
    """``(w, b)`` of the L2 logistic regression on unit-norm vectors."""
    clf = LogisticRegression(C=c_value, solver='lbfgs', max_iter=2000)
    clf.fit(check_vectors(x), np.asarray(is_male, dtype=int), sample_weight=weights)
    return clf.coef_[0], float(clf.intercept_[0])


def choose_c(
    x: np.ndarray,
    is_male: np.ndarray,
    participants: Sequence[str],
    weights: np.ndarray,
    grid: Iterable[float] = C_GRID,
) -> tuple[float, dict[float, float]]:
    """``C`` with the lowest weighted held-out log loss over participant-grouped folds."""
    x = check_vectors(x)
    y = np.asarray(is_male, dtype=int)
    groups = np.asarray(participants)
    n_splits = min(CV_FOLDS, len(set(participants)))
    scores: dict[float, float] = {}
    for c_value in grid:
        loss = 0.0
        total = 0.0
        for train, test in GroupKFold(n_splits=n_splits).split(x, y, groups):
            clf = LogisticRegression(C=c_value, solver='lbfgs', max_iter=2000)
            clf.fit(x[train], y[train], sample_weight=weights[train])
            p = clf.predict_proba(x[test])[:, 1]
            loss += (
                log_loss(y[test], p, sample_weight=weights[test], labels=[0, 1])
                * weights[test].sum()
            )
            total += weights[test].sum()
        scores[c_value] = loss / total
    return min(scores, key=lambda k: scores[k]), scores


def fit_platt(z: np.ndarray, is_male: np.ndarray, weights: np.ndarray) -> tuple[float, float]:
    """Platt scaling ``(a, c)`` of ``p_male = sigmoid(a z + c)`` with Platt's smoothed targets.

    The smoothed targets ``(N+ + 1) / (N+ + 2)`` and ``1 / (N- + 2)`` keep the fit finite on a
    separable calibration set. Each row enters twice, once per label, weighted by its target.
    """
    zz = np.asarray(z, dtype=np.float64)
    y = np.asarray(is_male, dtype=bool)
    n_pos, n_neg = int(y.sum()), int((~y).sum())
    t_pos = (n_pos + 1.0) / (n_pos + 2.0)
    t_neg = 1.0 / (n_neg + 2.0)
    target = np.where(y, t_pos, t_neg)
    x2 = np.concatenate([zz, zz])[:, None]
    y2 = np.concatenate([np.ones(len(zz), dtype=int), np.zeros(len(zz), dtype=int)])
    w2 = np.concatenate([weights * target, weights * (1.0 - target)])
    clf = LogisticRegression(C=math.inf, solver='lbfgs', max_iter=2000)
    clf.fit(x2, y2, sample_weight=w2)
    return float(clf.coef_[0][0]), float(clf.intercept_[0])
