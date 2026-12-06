"""The bank's window rule equals the app's, and pooling matches the engine's (plan A.4.2 policy)."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from speaker_bank import windows

from app.services import native_embedding_client as app_rule


@pytest.mark.parametrize(
    "length",
    [1, 1_600, 159_999, 160_000, 160_001, 250_000, 480_000, 9_600_000, 20_000_000],
)
def test_fit_to_window_equals_the_apps_function(length):
    samples = np.sin(np.arange(length, dtype=np.float32) / 7.0).astype(np.float32)
    ours, theirs = windows.fit_to_window(samples), app_rule.fit_to_window(samples)
    assert len(ours) == len(theirs)
    assert all(a.tobytes() == b.tobytes() for a, b in zip(ours, theirs, strict=True))


def test_constants_match_the_apps():
    assert windows.WINDOW_SAMPLES == app_rule.NATIVE_EMBEDDING_WINDOW_SAMPLES
    assert windows.MAX_TILES == app_rule.NATIVE_EMBEDDING_MAX_TILES


def test_empty_input_has_no_window():
    assert windows.fit_to_window(np.zeros(0, np.float32)) == []


def test_pooling_a_single_vector_gives_it_unit_length_and_quality_one():
    vec, quality = windows.pool_unit(np.asarray([[3.0, 4.0]]))
    assert vec.tolist() == pytest.approx([0.6, 0.8])
    assert quality == 1.0


def test_pooling_orthogonal_vectors_gives_the_diagonal_and_zero_quality():
    vec, quality = windows.pool_unit(np.asarray([[2.0, 0.0], [0.0, 7.0]]))
    assert vec.tolist() == pytest.approx([2**-0.5, 2**-0.5])
    assert quality == pytest.approx(0.0, abs=1e-9)


def test_opposite_vectors_and_zero_rows_have_no_direction():
    assert windows.pool_unit(np.asarray([[1.0, 0.0], [-1.0, 0.0]])) is None
    assert windows.pool_unit(np.zeros((2, 2))) is None
