"""The privacy export task: success passes through, the last attempt is flagged, a timeout is recorded."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest
from celery.exceptions import SoftTimeLimitExceeded

from app.services.privacy import export_queries
from app.tasks.privacy import privacy_export_task as task_mod


@pytest.fixture
def runner_calls(monkeypatch):
    outcome = SimpleNamespace(result={"status": "ready"}, raises=None, calls=[])

    def run_export(export_uuid, *, final_attempt=True):
        outcome.calls.append({"uuid": export_uuid, "final": final_attempt})
        if outcome.raises:
            raise outcome.raises
        return outcome.result

    monkeypatch.setattr(task_mod.runner, "run_export", run_export)
    return outcome


def test_success_returns_the_runner_result(runner_calls):
    export_uuid = str(uuid4())

    result = task_mod.privacy_export_build_task.apply(args=[export_uuid]).get()

    assert result == {"status": "ready"}
    assert runner_calls.calls == [{"uuid": export_uuid, "final": False}]


def test_only_the_last_retry_is_a_final_attempt(runner_calls):
    export_uuid = str(uuid4())

    task_mod.privacy_export_build_task.apply(args=[export_uuid], retries=task_mod.MAX_RETRIES).get()

    assert runner_calls.calls[-1]["final"] is True


def test_a_soft_time_limit_marks_the_row_failed_with_timeout(runner_calls, monkeypatch):
    runner_calls.raises = SoftTimeLimitExceeded()
    marked: list[tuple[int, str]] = []

    @contextmanager
    def fake_scope():
        yield object()

    monkeypatch.setattr("app.db.session_utils.session_scope", fake_scope)
    monkeypatch.setattr(export_queries, "get_by_uuid", lambda _db, _u: SimpleNamespace(id=42))
    monkeypatch.setattr(
        export_queries, "mark_failed", lambda _db, i, code: marked.append((i, code))
    )

    result = task_mod.privacy_export_build_task.apply(args=[str(uuid4())]).get()

    assert result == {"status": "failed", "code": "timeout"}
    assert marked == [(42, "timeout")]


def test_a_timeout_for_a_vanished_row_marks_nothing(runner_calls, monkeypatch):
    runner_calls.raises = SoftTimeLimitExceeded()
    marked: list = []

    @contextmanager
    def fake_scope():
        yield object()

    monkeypatch.setattr("app.db.session_utils.session_scope", fake_scope)
    monkeypatch.setattr(export_queries, "get_by_uuid", lambda _db, _u: None)
    monkeypatch.setattr(export_queries, "mark_failed", lambda *_a: marked.append(1))

    result = task_mod.privacy_export_build_task.apply(args=[str(uuid4())]).get()

    assert result["code"] == "timeout" and marked == []


def test_a_storage_outage_before_the_last_attempt_propagates_for_retry(runner_calls):
    runner_calls.raises = ConnectionError("minio down")

    outcome = task_mod.privacy_export_build_task.apply(args=[str(uuid4())])

    assert outcome.failed()
    assert isinstance(outcome.result, ConnectionError)
