"""Statistics and schedule of the paper run, against hand-computed small cases."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from paper_bench import plan
from paper_bench import schedule
from paper_bench import stats

pytestmark = pytest.mark.unit


def test_pooled_ratio_is_the_ratio_of_sums_not_the_mean_of_rates():
    # Rates 0.5 and 0.1 over 10 and 90 reference words: pooled 14/100, mean of rates 0.3.
    assert stats.pooled_ratio([5, 9], [10, 90]) == pytest.approx(0.14)
    assert stats.pooled_ratio([1], [0]) is None


def test_ratio_ci_contains_the_point_is_reproducible_and_needs_three_recordings():
    num = [5, 9, 4, 12, 7, 3]
    den = [100, 120, 80, 150, 90, 70]
    first = stats.ratio_ci(num, den, n_resamples=2000, seed=1)
    again = stats.ratio_ci(num, den, n_resamples=2000, seed=1)
    point = stats.pooled_ratio(num, den)
    assert first == again
    assert first.method == "bootstrap-BCa"
    assert first.low < point < first.high
    two = stats.ratio_ci(num[:2], den[:2], n_resamples=2000, seed=1)
    assert (two.low, two.high, two.method) == (None, None, "n/a")


def test_difference_ci_resamples_the_same_recordings_for_both_systems():
    den = [100.0] * 6
    a = ([5.0, 6.0, 7.0, 8.0, 9.0, 10.0], den)
    b = ([4.0, 5.0, 6.0, 7.0, 8.0, 9.0], den)  # exactly one error fewer in every recording
    point, ci = stats.difference_ci(a, b, n_resamples=2000, seed=3)
    assert point == pytest.approx(0.01)
    # Identical paired differences in every recording: no resample can move the estimate.
    assert ci.method == "n/a" or (ci.low == pytest.approx(0.01) and ci.high == pytest.approx(0.01))


def test_equivalence_inside_and_outside_the_margin():
    den = [1000.0] * 8
    a = ([50.0, 61.0, 47.0, 58.0, 52.0, 66.0, 49.0, 55.0], den)
    b = ([51.0, 60.0, 48.0, 57.0, 53.0, 65.0, 50.0, 54.0], den)  # differences of +-1 error in 1000
    wide = stats.equivalence(a, b, 0.01, n_resamples=2000, seed=5)
    narrow = stats.equivalence(a, b, 0.0001, n_resamples=2000, seed=5)
    assert wide.equivalent is True
    assert narrow.equivalent is False
    assert wide.better_ci95 is False  # the 95 % interval straddles zero


def test_a_clearly_lower_error_count_is_flagged_better_by_the_ci():
    den = [1000.0] * 8
    base = [50.0, 61.0, 47.0, 58.0, 52.0, 66.0, 49.0, 55.0]
    a = ([x - 10 + (i % 3) for i, x in enumerate(base)], den)
    b = (base, den)
    eq = stats.equivalence(a, b, 0.003, n_resamples=2000, seed=5)
    assert eq.better_ci95 is True
    assert eq.equivalent is False


def test_permutation_p_is_exact_for_small_n():
    # Three recordings, system a always one error higher: 2^3 swaps, statistic +-3/total at the two
    # extremes, so the two-sided p is 2/8.
    p = stats.paired_permutation_p([1, 1, 1], [0, 0, 0], 100.0, n_resamples=10_000, seed=1)
    assert p == pytest.approx(0.25)


def test_holm_matches_the_worked_example_and_keeps_input_order():
    adjusted = stats.holm_adjust({"a": 0.01, "b": 0.04, "c": 0.03})
    # sorted a .01*3=.03, c .03*2=.06, b .04*1=.04 -> running max .06
    assert adjusted == {
        "a": pytest.approx(0.03),
        "b": pytest.approx(0.06),
        "c": pytest.approx(0.06),
    }
    assert list(adjusted) == ["a", "b", "c"]
    assert stats.holm_adjust({"x": 0.6, "y": 0.9})["y"] == 1.0


def test_speed_ratio_of_a_system_twice_as_slow():
    y = [[10.0, 10.0], [20.0, 20.0], [30.0, 30.0]]
    x = [[20.0, 20.0], [40.0, 40.0], [60.0, 60.0]]
    got = stats.speed_ratio(x, y, n_resamples=500, seed=2)
    assert got.ratio == pytest.approx(2.0)
    assert got.geometric_mean_ratio == pytest.approx(2.0)
    assert got.lower_bound_one_sided_95 == pytest.approx(2.0)
    assert (got.n_recordings, got.n_passes_x, got.n_passes_y) == (3, 2, 2)


def test_speed_ratio_interval_widens_with_pass_noise_and_orders_correctly():
    y = [[10.0, 11.0], [20.0, 22.0], [30.0, 28.0], [15.0, 16.0]]
    x = [[21.0, 19.0], [41.0, 43.0], [58.0, 62.0], [29.0, 31.0]]
    got = stats.speed_ratio(x, y, n_resamples=2000, seed=2)
    assert got.ci95_two_sided.low < got.ratio < got.ci95_two_sided.high
    assert got.lower_bound_one_sided_95 > 1.0
    with pytest.raises(ValueError, match="grids"):
        stats.speed_ratio([[1.0]], [[1.0], [2.0]])


def test_identity_rate_and_cv():
    assert stats.identity_rate({"r1": ["a", "a", "b"]}) == pytest.approx(1 / 3)
    assert stats.identity_rate({"r1": ["a"]}) is None
    assert stats.coefficient_of_variation([10.0, 12.0]) == pytest.approx(1.4142135 / 11, rel=1e-5)
    assert stats.coefficient_of_variation([10.0]) is None


# ---- schedule ------------------------------------------------------------------------------


def test_pass_orders_are_a_permutation_reproduced_from_the_seed():
    ids = ["Bro011", "ES2004a", "IS1009a"]
    one = schedule.session_passes("W1", "C", ids)
    two = schedule.session_passes("W1", "C", ids)
    assert one == two
    assert [p.kind for p in one] == ["warmup", "timed", "timed"]
    assert all(sorted(p.order) == sorted(ids) for p in one)
    assert len({p.seed for p in one}) == 3
    other = schedule.session_passes("W1", "C", ids, schedule_seed=7)
    assert [p.seed for p in other] != [p.seed for p in one]


def _systems(window: str) -> list[str]:
    return [s.system for s in schedule.WINDOWS[window].sessions if s.kind == "timing"]


def test_window_two_reverses_the_order_of_window_one_for_the_shared_systems():
    w1, w2 = _systems("W1"), _systems("W2")
    assert w1.index("C") < w1.index("B")
    assert w2.index("B") < w2.index("C")
    assert {"A", "B", "C"} <= set(w1) and {"B-fp16", "B", "C"} == set(w2)


def test_the_t8_windows_are_abba_and_every_one_of_the_thirteen_windows_exists():
    assert sorted(schedule.WINDOWS, key=lambda w: int(w[1:])) == [f"W{i}" for i in range(1, 14)]
    assert _systems("W7") == ["C", "B"] and _systems("W8") == ["B", "C"]
    assert schedule.WINDOWS["W7"].set_name == "paper_timing_t8"


def test_each_window_fits_in_sixty_minutes_on_its_own_set():
    for window, win in schedule.WINDOWS.items():
        groups = plan.groups_of(win.set_name)
        total = sum(e["duration_s"] for g in groups for e in g.entries)
        n_files = sum(len(g.entries) for g in groups)
        minutes = [m for _, m in schedule.window_plan(window, total, n_files)]
        assert sum(minutes) < 60, (window, minutes)
    assert schedule.session_fits(30.0, 25.0)
    assert not schedule.session_fits(10.0, 25.0)


def test_passes_are_one_warmup_then_timed_passes_at_every_concurrency_level():
    ids = ["a", "b", "c", "d"]
    passes = schedule.session_passes("W9", "A", ids, timed=2, levels=(4, 8))
    assert [(p.kind, p.concurrency) for p in passes] == [
        ("warmup", 4),
        ("timed", 4),
        ("timed", 4),
        ("timed", 8),
        ("timed", 8),
    ]
    assert len({p.seed for p in passes}) == len(passes)
