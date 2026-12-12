"""``fixtures.heaviest_first`` orders whole files by descending recorded weight and nothing else."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from fixtures import heaviest_first as hf

DURATIONS = {
    "tests/a.py::t1": 1.0,
    "tests/a.py::t2": 1.0,  # a.py = 2.0
    "tests/b.py::t1": 10.0,  # b.py = 10.0
    "tests/c.py::t1": 5.0,  # c.py = 5.0
    "tests/e.py::t1": 3.0,  # e.py = 3.0  -> median of (2, 10, 5, 3) = 4.0
}


def _order(ids: list[str], durations: dict[str, float]) -> list[str]:
    return [ids[i] for i in hf.heaviest_first(ids, durations)]


def test_files_run_heaviest_first_and_in_file_order_is_kept() -> None:
    ids = ["tests/a.py::t1", "tests/a.py::t2", "tests/b.py::t1", "tests/c.py::t1"]
    assert _order(ids, DURATIONS) == [
        "tests/b.py::t1",
        "tests/c.py::t1",
        "tests/a.py::t1",
        "tests/a.py::t2",
    ]


def test_in_file_order_is_collection_order_not_duration_order() -> None:
    ids = ["tests/b.py::z_slow", "tests/b.py::a_fast"]
    assert _order(ids, {"tests/b.py::z_slow": 9.0, "tests/b.py::a_fast": 0.1}) == ids


def test_a_file_with_no_timing_gets_the_median() -> None:
    # median 4.0: lands between c.py (5.0) and e.py (3.0)
    ids = ["tests/e.py::t1", "tests/new.py::t1", "tests/c.py::t1"]
    assert _order(ids, DURATIONS) == ["tests/c.py::t1", "tests/new.py::t1", "tests/e.py::t1"]


def test_ties_keep_collection_order() -> None:
    ids = ["tests/x.py::t", "tests/y.py::t", "tests/z.py::t"]
    assert _order(ids, {}) == ids
    assert _order(ids, {"tests/x.py::t": 1, "tests/y.py::t": 1, "tests/z.py::t": 1}) == ids


def test_a_group_inside_one_file_stays_contiguous() -> None:
    ids = ["tests/a.py::g1[x]", "tests/a.py::g2", "tests/b.py::t1", "tests/a.py::g3"]
    out = _order(ids, DURATIONS)
    assert out == ["tests/b.py::t1", "tests/a.py::g1[x]", "tests/a.py::g2", "tests/a.py::g3"]


def test_the_result_is_a_permutation_so_no_test_is_dropped() -> None:
    ids = [f"tests/f{i % 7}.py::t{i}" for i in range(50)]
    assert sorted(hf.heaviest_first(ids, DURATIONS)) == list(range(50))


def test_the_hook_reorders_items_in_place(monkeypatch, tmp_path: Path) -> None:
    path = tmp_path / ".test_durations"
    path.write_text(json.dumps(DURATIONS))
    monkeypatch.setattr(hf, "DURATIONS_FILE", path)
    items = [SimpleNamespace(nodeid=n) for n in ("tests/a.py::t1", "tests/b.py::t1")]
    hf.pytest_collection_modifyitems(None, items)
    assert [i.nodeid for i in items] == ["tests/b.py::t1", "tests/a.py::t1"]


def test_the_hook_does_nothing_without_a_durations_file(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(hf, "DURATIONS_FILE", tmp_path / "missing")
    items = [SimpleNamespace(nodeid=n) for n in ("tests/a.py::t1", "tests/b.py::t1")]
    hf.pytest_collection_modifyitems(None, items)
    assert [i.nodeid for i in items] == ["tests/a.py::t1", "tests/b.py::t1"]


def test_the_shipped_durations_file_is_readable_json() -> None:
    assert hf.DURATIONS_FILE.is_file()
    assert hf._load(hf.DURATIONS_FILE)
