"""A built dataset's roster supplies the load test's pool identities (plan 7.4, "roster")."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.fixtures import locust_stub as stub


@pytest.fixture
def scenario():
    mp = pytest.MonkeyPatch()
    try:
        module = stub.load_modules(mp)["scenario"]
        yield module
    finally:
        module._roster.clear()
        mp.undo()


def _roster(tmp_path: Path, n: int) -> Path:
    path = tmp_path / "roster.jsonl"
    path.write_text(
        "\n".join(json.dumps({"email": f"ds-{i}@loadtest.invalid"}) for i in range(1, n + 1))
    )
    return path


def test_without_a_roster_identities_are_the_seeds(scenario) -> None:
    assert scenario.identity(7) == "perf-7@loadtest.invalid"
    assert scenario.password_for("perf-7@loadtest.invalid") == "loadtest-password"


def test_the_pool_comes_from_the_roster_and_the_privileged_identities_stay_the_seeds(
    scenario, tmp_path
) -> None:
    scenario.use_roster(_roster(tmp_path, 3))
    assert [scenario.identity(i) for i in (1, 2, 3)] == [
        f"perf-{i}@loadtest.invalid" for i in (1, 2, 3)
    ]
    assert [scenario.identity(i) for i in (4, 5, 6, 7)] == [
        "ds-1@loadtest.invalid",
        "ds-2@loadtest.invalid",
        "ds-3@loadtest.invalid",
        "ds-1@loadtest.invalid",
    ]


def test_roster_bots_sign_in_with_the_bot_password_from_the_environment(
    scenario, tmp_path, monkeypatch
) -> None:
    scenario.use_roster(_roster(tmp_path, 2))
    monkeypatch.setenv("OTLOAD_BOT_PASSWORD", "from-env")
    assert scenario.password_for("ds-1@loadtest.invalid") == "from-env"
    assert scenario.password_for("perf-2@loadtest.invalid") == "loadtest-password"
    monkeypatch.delenv("OTLOAD_BOT_PASSWORD")
    with pytest.raises(scenario.NotIsolatedError, match="OTLOAD_BOT_PASSWORD"):
        scenario.password_for("ds-1@loadtest.invalid")


def test_an_empty_roster_is_refused(scenario, tmp_path) -> None:
    empty = tmp_path / "r.jsonl"
    empty.write_text("\n")
    with pytest.raises(ValueError, match="no bots"):
        scenario.use_roster(empty)
