"""The verifier's pure parts: shape skeletons and diff, sampling, result semantics (plan 7.5)."""

from __future__ import annotations

from typing import Any

import pytest

from app.scripts.scale_dataset import verify_api
from app.scripts.scale_dataset.verify import FIDELITY_HINT
from app.scripts.scale_dataset.verify_checks import Check
from app.scripts.scale_dataset.verify_checks import sample_every
from app.scripts.scale_dataset.verify_checks import shape_diff
from app.scripts.scale_dataset.verify_checks import shape_of


def test_shape_of_reduces_values_to_keys_and_types() -> None:
    doc = {"b": [{"x": 1, "y": "s"}, {"x": 2, "y": "t"}], "a": None, "c": True, "d": 1.5, "e": []}
    assert shape_of(doc) == {
        "a": "null",
        "b": [{"x": "number", "y": "string"}],
        "c": "bool",
        "d": "number",
        "e": [],
    }


def test_shape_diff_reports_missing_unexpected_and_retyped_fields() -> None:
    expected = shape_of({"id": 1, "title": "t", "tags": [{"n": "a"}]})
    assert shape_diff(expected, shape_of({"id": 2, "title": "u", "tags": [{"n": "b"}]})) == []
    diffs = shape_diff(expected, shape_of({"id": "x", "extra": 1, "tags": [{"n": 3}]}))
    assert "$.title: missing" in diffs
    assert "$.extra: unexpected" in diffs
    assert any(d.startswith("$.id") for d in diffs)
    assert any(d.startswith("$.tags[].n") for d in diffs)


def test_a_null_or_empty_list_on_either_side_is_not_a_shape_change() -> None:
    assert shape_diff(shape_of({"s": None}), shape_of({"s": {"a": 1}})) == []
    assert shape_diff(shape_of({"s": {"a": 1}}), shape_of({"s": None})) == []
    assert shape_diff(shape_of({"l": []}), shape_of({"l": [1]})) == []


def test_sample_is_deterministic_evenly_spread_and_bounded() -> None:
    items = list(range(10_000))
    s = sample_every(items, 0.01)
    assert s == sample_every(items, 0.01)
    assert len(s) == 100
    assert s[0] == 0 and s[-1] > 9_800
    assert len(sample_every(items, 0.0001)) == 20  # the floor
    assert len(sample_every(items, 1.0)) == 1000  # the cap
    assert sample_every([], 0.5) == []
    assert sample_every([1, 2, 3], 0.5) == [1, 2, 3]


def test_not_measured_is_reported_but_is_not_a_pass_or_a_failure() -> None:
    assert Check("x", "pass", "").ok and Check("x", "not-measured", "").ok
    assert not Check("x", "fail", "").ok


def test_the_fidelity_item_points_at_the_existing_gate_instead_of_repeating_it() -> None:
    assert "fidelity_ab.py" in FIDELITY_HINT


def test_shape_check_without_a_recorded_shape_is_not_measured() -> None:
    bot: dict[str, Any] = {"email": "x", "owned_files": ["u"]}
    result = verify_api.shape_check("http://nowhere.invalid", "pw", bot, None)
    assert result.status == "not-measured"


def test_foreign_file_refusal_needs_two_bots() -> None:
    result = verify_api.foreign_file_refused(
        "http://nowhere.invalid", "pw", [{"email": "x", "owned_files": []}]
    )
    assert result.status == "not-measured"


def test_spot_check_fails_a_bot_with_no_canaries_instead_of_passing_vacuously() -> None:
    roster = [{"email": "a", "owned_files": [], "own_canaries": [], "foreign_canaries": []}]
    result = verify_api.spot_check("http://nowhere.invalid", "pw", roster)
    assert result.status == "fail"
    assert "roster has no owned file" in result.detail


def test_login_failure_surfaces(monkeypatch: pytest.MonkeyPatch) -> None:
    class Resp:
        def raise_for_status(self) -> None:
            raise RuntimeError("401")

    class Session:
        def post(self, *a: Any, **k: Any) -> Resp:
            return Resp()

    monkeypatch.setattr(verify_api.requests, "Session", Session)
    with pytest.raises(RuntimeError, match="401"):
        verify_api.login("http://x", "e", "p")


def test_the_cross_tenant_file_probe_asks_for_a_file_the_bot_was_not_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    class Resp:
        status_code = 404

    class Session:
        def get(self, url: str, **_kw: Any) -> Resp:
            asked.append(url)
            return Resp()

    monkeypatch.setattr(verify_api, "login", lambda *_a: Session())
    roster = [
        {"email": "a", "owned_files": ["a1"], "foreign_files": ["not-shared"]},
        {"email": "b", "owned_files": ["shared-to-a"], "foreign_files": []},
    ]
    result = verify_api.foreign_file_refused("http://x.invalid", "pw", roster)
    assert result.status == "pass"
    assert asked == ["http://x.invalid/api/files/not-shared"]
