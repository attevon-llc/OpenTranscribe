"""Fit the split head (AMI train, Platt on AMI dev) and the shipped head (everything, OOF Platt)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

import numpy as np
from sklearn.model_selection import GroupKFold

from gender_head import model, splits


@dataclass(slots=True)
class Labelled:
    """Vectors with their participant, sex (``M``/``F``), side, speech seconds and source row."""

    x: np.ndarray
    participant: list[str]
    sex: np.ndarray
    side: list[str]
    speech_s: np.ndarray
    rows: list[dict[str, Any]]

    def select(self, mask: np.ndarray) -> Labelled:
        """Return the rows selected by the boolean ``mask``."""
        idx = np.flatnonzero(mask)
        return Labelled(
            self.x[idx],
            [self.participant[i] for i in idx],
            self.sex[idx],
            [self.side[i] for i in idx],
            self.speech_s[idx],
            [self.rows[i] for i in idx],
        )

    def on_side(self, *sides: str) -> Labelled:
        """Return the rows whose split side is one of ``sides``."""
        return self.select(np.array([s in sides for s in self.side], dtype=bool))

    @property
    def is_male(self) -> np.ndarray:
        """Return a boolean array that is true where the label is male."""
        return cast(np.ndarray, self.sex == 'M')

    def __len__(self) -> int:
        """Return the number of rows."""
        return len(self.participant)


def label_rows(
    x: np.ndarray,
    rows: list[dict[str, Any]],
    sex_of: dict[str, str],
    split: splits.Split | None,
) -> Labelled:
    """Attach sex and side to bank rows; rows of excluded or unknown participants are dropped.

    ``split`` is ``None`` for a corpus that is wholly one side (ICSI: side ``cross``).
    """
    keep: list[int] = []
    sides: list[str] = []
    for i, row in enumerate(rows):
        pid = row['participant_id']
        if pid not in sex_of:
            continue
        side = 'cross' if split is None else split.side_of_pair(pid, row['split'])
        if side is None:
            continue
        keep.append(i)
        sides.append(side)
    return Labelled(
        x[keep],
        [rows[i]['participant_id'] for i in keep],
        np.array([sex_of[rows[i]['participant_id']] for i in keep]),
        sides,
        np.array([float(rows[i]['speech_s']) for i in keep]),
        [rows[i] for i in keep],
    )


def fit_split_head(
    train: Labelled, dev: Labelled, fingerprint: model.Fingerprint
) -> tuple[model.GenderHead, dict[str, Any]]:
    """The head the study evaluates: ``C`` by grouped CV on train, Platt on dev only."""
    splits.check_disjoint(zip(train.participant, train.side, strict=True))
    weights = model.participant_weights(train.participant, train.is_male)
    best_c, cv = model.choose_c(train.x, train.is_male, train.participant, weights)
    w, b = model.fit_linear(train.x, train.is_male, weights, best_c)
    raw = model.GenderHead.from_fit(w, b, 1.0, 0.0, fingerprint)
    z_dev = raw.logit(dev.x)
    a, c = model.fit_platt(
        z_dev, dev.is_male, model.participant_weights(dev.participant, dev.is_male)
    )
    head = model.GenderHead.from_fit(w, b, a, c, fingerprint)
    report = {
        'c': best_c,
        'cv_log_loss': {str(k): v for k, v in cv.items()},
        'train_vectors': len(train),
        'train_participants': len(set(train.participant)),
        'dev_vectors': len(dev),
        'dev_participants': len(set(dev.participant)),
        'platt': {'a': float(head.a[0]), 'c': float(head.c[0])},
    }
    return head, report


def fit_final_head(
    everything: Labelled, c_value: float, fingerprint: model.Fingerprint, abstain_below_s: float
) -> tuple[model.GenderHead, dict[str, Any]]:
    """The shipped head: refit on all participants; Platt on out-of-fold logits (no held-out set left)."""
    weights = model.participant_weights(everything.participant, everything.is_male)
    groups = np.asarray(everything.participant)
    y = everything.is_male.astype(int)
    oof = np.zeros(len(everything))
    folds = min(model.CV_FOLDS, len(set(everything.participant)))
    for tr, te in GroupKFold(n_splits=folds).split(everything.x, y, groups):
        w_f, b_f = model.fit_linear(everything.x[tr], y[tr], weights[tr], c_value)
        oof[te] = everything.x[te] @ w_f + b_f
    a, c = model.fit_platt(oof, everything.is_male, weights)
    w, b = model.fit_linear(everything.x, y, weights, c_value)
    head = model.GenderHead.from_fit(w, b, a, c, fingerprint, abstain_below_s)
    return head, {
        'c': c_value,
        'vectors': len(everything),
        'participants': len(set(everything.participant)),
        'platt': {'a': float(head.a[0]), 'c': float(head.c[0])},
        'calibration': 'sigmoid on out-of-fold logits (GroupKFold by participant)',
    }
