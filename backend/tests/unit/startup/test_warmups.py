"""Startup warm-ups: each runs once, a failing one logs and never blocks startup."""

from __future__ import annotations

import asyncio
import logging
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from app.services.chat import reranker_probe
from app.services.chat import usage as chat_usage
from app.services.redaction import detector_probe
from app.services.search import neural_bootstrap
from app.services.search.neural_bootstrap import BootstrapResult
from app.startup import warmups
from app.utils import boot_once
from app.utils import task_lock


@pytest.fixture
def neural(monkeypatch):
    """The neural bootstrap fast path with every collaborator observable."""
    n = SimpleNamespace(
        enabled=True,
        elected=True,
        acquired=True,
        runs=0,
        result=BootstrapResult(state="ok", stage=None, detail=None, model_id="m1"),
        elections=[],
    )
    monkeypatch.setattr(warmups.settings, "OPENSEARCH_NEURAL_SEARCH_ENABLED", True, raising=False)
    monkeypatch.setattr(warmups, "NEURAL_BOOTSTRAP_STARTUP_DELAY_SECONDS", 0)

    def elect(name):
        n.elections.append(name)
        return n.elected

    def ensure():
        n.runs += 1
        return n.result

    @contextmanager
    def lease(_key, timeout=0):
        yield n.acquired

    monkeypatch.setattr(boot_once, "run_once_per_boot", elect)
    monkeypatch.setattr(neural_bootstrap, "ensure_neural_search_bootstrap", ensure)
    monkeypatch.setattr(task_lock.task_lock_manager, "acquire_lock", lease)
    return n


def _run():
    asyncio.run(warmups._initialize_neural_search())


def test_a_healthy_start_runs_the_bootstrap_once_and_says_so(neural, caplog):
    with caplog.at_level(logging.INFO):
        _run()

    assert neural.runs == 1 and neural.elections == ["neural_search_bootstrap"]
    assert "Neural search bootstrap ready (model=m1)" in caplog.text


def test_disabled_neural_search_does_nothing(neural, monkeypatch):
    monkeypatch.setattr(warmups.settings, "OPENSEARCH_NEURAL_SEARCH_ENABLED", False, raising=False)

    _run()

    assert neural.runs == 0 and neural.elections == []


def test_a_replica_that_lost_the_boot_election_does_not_bootstrap(neural):
    neural.elected = False

    _run()

    assert neural.runs == 0


def test_a_beat_run_holding_the_lock_makes_startup_skip(neural, caplog):
    neural.acquired = False

    with caplog.at_level(logging.INFO):
        _run()

    assert neural.runs == 0 and "startup path skipping" in caplog.text


def test_a_degraded_bootstrap_warns_and_names_the_stage(neural, caplog):
    neural.result = BootstrapResult(state="degraded", stage="deploy", detail="slow", model_id=None)

    with caplog.at_level(logging.WARNING):
        _run()

    assert "degraded at startup (stage=deploy: slow)" in caplog.text


def test_a_crashing_bootstrap_is_logged_and_does_not_raise(neural, monkeypatch, caplog):
    def boom():
        raise RuntimeError("opensearch gone")

    monkeypatch.setattr(neural_bootstrap, "ensure_neural_search_bootstrap", boom)

    with caplog.at_level(logging.ERROR):
        _run()

    assert "Error initializing neural search: opensearch gone" in caplog.text


@pytest.mark.parametrize(
    ("hook", "module", "attr", "label"),
    [
        (warmups._register_chat_usage_hook, chat_usage, "register", "Chat usage hook registration"),
        (
            warmups._start_redaction_probe,
            detector_probe,
            "start_detector_probe",
            "Redaction detector probe",
        ),
        (
            warmups._start_reranker_probe,
            reranker_probe,
            "start_reranker_probe",
            "Chat reranker probe",
        ),
    ],
)
def test_each_hook_calls_its_starter_once_and_a_failure_is_non_fatal(
    monkeypatch, caplog, hook, module, attr, label
):
    calls: list[int] = []
    monkeypatch.setattr(module, attr, lambda: calls.append(1))
    hook()
    assert calls == [1]

    def boom():
        raise RuntimeError("probe broke")

    monkeypatch.setattr(module, attr, boom)
    with caplog.at_level(logging.WARNING):
        hook()

    assert label in caplog.text and "non-fatal" in caplog.text


def test_a_refused_database_role_exits_the_process(monkeypatch, caplog):
    from app.db import role_check

    def refuse(_engine):
        raise RuntimeError("runtime role owns the tables")

    monkeypatch.setattr(role_check, "enforce_runtime_role", refuse)

    with caplog.at_level(logging.CRITICAL), pytest.raises(SystemExit) as stop:
        warmups._enforce_database_role_or_exit()

    assert stop.value.code == 1
    assert "runtime role owns the tables" in caplog.text


def test_an_effective_database_role_returns_quietly(monkeypatch):
    from app.db import role_check

    checked: list[int] = []
    monkeypatch.setattr(role_check, "enforce_runtime_role", lambda _engine: checked.append(1))

    warmups._enforce_database_role_or_exit()

    assert checked == [1]


def test_a_failing_tenancy_log_is_non_fatal(monkeypatch, caplog):
    @contextmanager
    def broken():
        raise RuntimeError("no database yet")
        yield

    monkeypatch.setattr("app.db.session_utils.session_scope", broken)

    with caplog.at_level(logging.WARNING):
        warmups._log_tenancy_mode_at_startup()

    assert "Tenancy mode startup check failed (non-fatal)" in caplog.text
