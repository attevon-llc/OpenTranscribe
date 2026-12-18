"""The bank's window rule equals the engine's constants, and pooling is hand-checked (plan A.4.2 policy)."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import numpy as np
import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from speaker_bank import windows

_ENGINE_EMBED = Path(__file__).resolve().parents[4] / "engine/crates/ot-engine-diar/src/embed.rs"


def _engine_const(name: str) -> int:
    match = re.search(rf"pub const {name}: usize = ([0-9_]+);", _ENGINE_EMBED.read_text())
    assert match, f"{name} not found in embed.rs"
    return int(match.group(1).replace("_", ""))


def test_constants_match_the_engines():
    assert _engine_const("WINDOW_SAMPLES") == windows.WINDOW_SAMPLES
    assert _engine_const("MAX_TILES") == windows.MAX_TILES


def test_a_short_clip_is_repeated_to_fill_one_window():
    clip = np.arange(1, 4, dtype=np.float32)
    (window,) = windows.fit_to_window(clip)
    assert window.shape == (windows.WINDOW_SAMPLES,)
    assert window[:7].tolist() == [1, 2, 3, 1, 2, 3, 1]


@pytest.mark.parametrize(
    ("length", "tiles"),
    [
        (windows.WINDOW_SAMPLES, 1),
        (windows.WINDOW_SAMPLES + 1, 1),
        (2 * windows.WINDOW_SAMPLES + 5, 2),
        (windows.MAX_TILES * windows.WINDOW_SAMPLES * 3, windows.MAX_TILES),
    ],
)
def test_a_long_clip_gives_evenly_spaced_full_windows(length, tiles):
    samples = np.arange(length, dtype=np.float32)
    out = windows.fit_to_window(samples)
    assert len(out) == tiles
    assert all(w.shape == (windows.WINDOW_SAMPLES,) for w in out)
    assert out[0][0] == 0
    if tiles > 1:
        assert out[-1][-1] == samples[-1]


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
