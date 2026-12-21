"""The e2e search checks wait for the file's search indexing, then search, and say which failed.

Search indexing is a post-processing task queued after a file reaches ``completed``, so a
search right after completion can find nothing for a legitimate reason. The old checks polled
the search endpoint blindly and reported every outcome as "search never found the file": a
file whose indexing failed, one whose indexing was still retrying and one that was indexed
but could not be found all read the same. These cases pin that the helpers tell them apart.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

E2E_DIR = Path(__file__).resolve().parents[2] / "e2e"
FILE_UUID = "01a29597-f1a0-7000-88f7-269b01b51c73"
BACKEND = "http://backend.test"


@pytest.fixture(scope="module")
def readiness():
    spec = importlib.util.spec_from_file_location(
        "e2e_search_readiness", E2E_DIR / "search_readiness.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    yield module
    sys.modules.pop(spec.name, None)


class _Response:
    def __init__(self, body: dict, status_code: int = 200) -> None:
        self._body = body
        self.status_code = status_code
        self.ok = status_code < 400
        self.text = str(body)

    def json(self) -> dict:
        return self._body


class _Session:
    """Answers the post-processing and search routes from scripted lists (last entry repeats)."""

    def __init__(self, states: list[str | None], searches: list[dict] | None = None) -> None:
        self._states = states
        self._searches = searches or [_hits(1)]
        self.status_reads = 0
        self.search_reads = 0
        self.search_params: list[dict] = []

    def get(self, url: str, params: dict | None = None, timeout: float = 0) -> _Response:
        if url == f"{BACKEND}/api/files/{FILE_UUID}/post-processing":
            state = self._states[min(self.status_reads, len(self._states) - 1)]
            self.status_reads += 1
            tasks = {} if state is None else {"search_indexing": {"state": state, "at": 1.0}}
            return _Response({"file_id": FILE_UUID, "run_at": 1.0, "tasks": tasks})
        if url == f"{BACKEND}/api/search":
            body = self._searches[min(self.search_reads, len(self._searches) - 1)]
            self.search_reads += 1
            self.search_params.append(dict(params or {}))
            return _Response(body)
        raise AssertionError(f"unexpected GET {url}")


def _hits(n: int) -> dict:
    return {"total_results": n, "results": [{"file_uuid": FILE_UUID}] * n}


class _Clock:
    """A monotonic clock that only moves when the helper sleeps."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _wait(readiness, session: _Session, timeout_s: float = 60) -> None:
    clock = _Clock()
    readiness.wait_for_search_index(
        session, BACKEND, FILE_UUID, timeout_s=timeout_s, clock=clock, sleep=clock.sleep
    )


class TestMustFire:
    """Each way the file can fail to be searchable is reported as itself."""

    def test_indexing_still_started_at_the_deadline_names_the_retry(self, readiness):
        session = _Session(["queued", "started"])

        with pytest.raises(pytest.fail.Exception) as failure:
            _wait(readiness, session)

        message = str(failure.value)
        assert "did not finish within 60s" in message
        assert "'started'" in message
        assert "retry" in message, "a task held at started is retrying: the message must say so"
        assert session.search_reads == 0, "search must not be blamed while indexing is pending"

    def test_failed_indexing_fails_at_once_without_waiting_out_the_window(self, readiness):
        session = _Session(["queued", "failed"])

        with pytest.raises(pytest.fail.Exception) as failure:
            _wait(readiness, session)

        assert "ended 'failed'" in str(failure.value)
        assert session.status_reads == 2

    def test_skipped_indexing_is_a_failure_not_a_pass(self, readiness):
        session = _Session(["skipped"])

        with pytest.raises(pytest.fail.Exception) as failure:
            _wait(readiness, session)

        assert "ended 'skipped'" in str(failure.value)

    def test_a_file_with_no_reported_indexing_says_so(self, readiness):
        session = _Session([None])

        with pytest.raises(pytest.fail.Exception) as failure:
            _wait(readiness, session, timeout_s=10)

        assert "never reported" in str(failure.value)

    def test_an_indexed_file_search_cannot_find_comes_back_empty(self, readiness):
        clock = _Clock()
        session = _Session(["done"], searches=[_hits(0)])

        body = readiness.search_until_found(
            session, BACKEND, FILE_UUID, "Three", clock=clock, sleep=clock.sleep
        )

        assert body["total_results"] == 0
        assert clock.now >= readiness.VISIBLE_AFTER_INDEX_S
        assert session.search_reads > 1


class TestMustPass:
    """An indexed file the search finds passes without spending the window."""

    def test_indexing_done_returns_at_once(self, readiness):
        session = _Session(["queued", "started", "done"])

        _wait(readiness, session)

        assert session.status_reads == 3

    def test_search_returns_the_first_body_with_a_hit_scoped_to_the_file(self, readiness):
        clock = _Clock()
        session = _Session(["done"], searches=[_hits(0), _hits(1)])

        body = readiness.search_until_found(
            session, BACKEND, FILE_UUID, "Three", clock=clock, sleep=clock.sleep
        )

        assert body["total_results"] == 1
        assert session.search_reads == 2
        assert session.search_params[-1] == {"q": "Three", "file_uuid": FILE_UUID}
