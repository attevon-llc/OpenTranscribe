"""How much two clusterings of the same slots agree once their label names are matched.

Cluster ids are arbitrary names, so two runs that group slots identically can number them
differently. The agreement is the share of slots that keep the same group under the best one-to-one
renaming (an assignment problem on the contingency table,
https://docs.scipy.org/doc/scipy/reference/generated/scipy.optimize.linear_sum_assignment.html),
which is the "agreement after optimal label mapping" of plan row W-3.
"""

from __future__ import annotations

import numpy as np
from scipy.optimize import linear_sum_assignment


def matched_slots(a: np.ndarray, b: np.ndarray) -> int:
    """Slots that share a group under the best renaming of ``b``'s labels onto ``a``'s."""
    if a.shape != b.shape:
        raise ValueError(f'label arrays differ in shape: {a.shape} against {b.shape}')
    if a.size == 0:
        return 0
    rows = np.unique(a, return_inverse=True)[1]
    cols = np.unique(b, return_inverse=True)[1]
    table = np.zeros((rows.max() + 1, cols.max() + 1), dtype=np.int64)
    np.add.at(table, (rows, cols), 1)
    picked_rows, picked_cols = linear_sum_assignment(table, maximize=True)
    return int(table[picked_rows, picked_cols].sum())


def differing_slots(a: np.ndarray, b: np.ndarray) -> int:
    """Slots whose group differs under the best renaming."""
    return int(a.size) - matched_slots(a, b)
