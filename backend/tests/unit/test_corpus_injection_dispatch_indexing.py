"""``dispatch_indexing(mode="eager")`` runs the indexing task once and reports its failure.

In a 2026-12 integration run the engine refused to embed, ``index_transcript_search_task`` failed, and its
own retry (which runs immediately, in-process, under ``apply``) repeated the failure for the
whole retry horizon: the integration phase waited 900 s per test for chunks that never came.
Eager mode has no broker to hand a delayed retry to, so it must make exactly one attempt and
raise with the task's own error text.
"""

from __future__ import annotations

from typing import Any
from typing import cast

import pytest

from app.scripts.corpus_injection import injector
from app.services.search import index_retry
from app.tasks.search import search_indexing_task

pytestmark = pytest.mark.unit


class _Record:
    """The two fields ``dispatch_indexing`` reads."""

    media_file_id = 7
    file_uuid = "f-uuid"


RECORD = cast("injector.InjectionRecord", _Record())


class _Eager:
    id = "task-1"

    def __init__(self, result: object, *, failed: bool = False) -> None:
        self.result = result
        self._failed = failed

    def failed(self) -> bool:
        return self._failed


@pytest.fixture
def apply_calls(monkeypatch):
    calls: list[dict[str, Any]] = []

    def install(outcome: _Eager) -> list[dict]:
        def apply(**kwargs):
            calls.append(kwargs)
            return outcome

        monkeypatch.setattr(search_indexing_task.index_transcript_search_task, "apply", apply)
        return calls

    return install


def test_a_failed_eager_run_raises_with_the_tasks_own_error_text(apply_calls):
    apply_calls(
        _Eager({"status": "failed", "file_id": 7, "error": "Embedding server answered 503: oom"})
    )

    with pytest.raises(injector.IndexingFailedError, match="answered 503: oom"):
        injector.dispatch_indexing(RECORD, 1, mode="eager")


def test_a_task_that_raised_is_reported_the_same_way(apply_calls):
    apply_calls(_Eager(RuntimeError("opensearch unreachable"), failed=True))

    with pytest.raises(injector.IndexingFailedError, match="opensearch unreachable"):
        injector.dispatch_indexing(RECORD, 1, mode="eager")


def test_eager_mode_makes_one_attempt_by_starting_at_the_retry_ceiling(apply_calls):
    calls = apply_calls(_Eager({"status": "success", "chunk_count": 3}))

    task_id = injector.dispatch_indexing(RECORD, 1, mode="eager")

    assert task_id == "task-1"
    assert calls == [{"args": [7, "f-uuid", 1], "retries": index_retry.max_retry_attempts()}]
