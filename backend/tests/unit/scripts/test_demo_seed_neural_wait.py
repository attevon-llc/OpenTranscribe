"""The demo seed waits for neural search, and refuses to seed without it.

An item indexed before the embedding model is ready keeps text-only chunks for good, and the
demo runs no worker afterwards to repair them. Found when an isolated demo seeded all 56
items keyword-only because its model never registered.
"""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.scripts.demo_seed import neural_ready


def _result(state: str) -> SimpleNamespace:
    return SimpleNamespace(state=state, stage="register_deploy", detail="no model")


@contextmanager
def _lock(acquired: bool):
    @contextmanager
    def acquire(_key, timeout):
        yield acquired

    with patch("app.utils.task_lock.task_lock_manager.acquire_lock", side_effect=acquire):
        yield


@pytest.mark.parametrize("state", ["ok", "disabled"])
def test_ready_or_disabled_lets_the_seed_start(state):
    with (
        _lock(True),
        patch(
            "app.services.search.neural_bootstrap.ensure_neural_search_bootstrap",
            return_value=_result(state),
        ),
    ):
        assert neural_ready.wait_for_neural_search(timeout=0, poll=0) is True


def test_a_degraded_bootstrap_refuses_with_the_reason(capsys):
    """Must fire: seeding now would index every item without embeddings."""
    with (
        _lock(True),
        patch(
            "app.services.search.neural_bootstrap.ensure_neural_search_bootstrap",
            return_value=_result("degraded"),
        ),
    ):
        assert neural_ready.wait_for_neural_search(timeout=0, poll=0) is False
    assert "register_deploy: no model" in capsys.readouterr().err


def test_a_model_that_becomes_ready_is_waited_for():
    results = iter([_result("degraded"), _result("degraded"), _result("ok")])
    with (
        _lock(True),
        patch(
            "app.services.search.neural_bootstrap.ensure_neural_search_bootstrap",
            side_effect=lambda: next(results),
        ),
    ):
        assert neural_ready.wait_for_neural_search(timeout=60, poll=0) is True


def test_the_bootstrap_never_runs_beside_another_holder_of_its_lock():
    with (
        _lock(False),
        patch(
            "app.services.search.neural_bootstrap.ensure_neural_search_bootstrap",
            side_effect=AssertionError("ran without the lock"),
        ),
    ):
        assert neural_ready.wait_for_neural_search(timeout=0, poll=0) is False
