"""``tests.fixtures.index_wait``: fail fast on a stuck or failed indexing task, never wait it out.

The live-stack fixtures used to sleep out their whole budget (900 s per test) for chunks that a
parked or failed indexing task meant would never arrive, then report only "never indexed". The
decision logic is pinned here with a fake clock and fake readers, no stack; the task-state
reader is pinned against the test database.
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime
from unittest.mock import patch

import pytest

from app.models.media import MediaFile
from app.models.media import Task
from tests.fixtures import index_wait
from tests.fixtures.index_wait import NO_TASK_YET
from tests.fixtures.index_wait import IndexingError
from tests.fixtures.index_wait import IndexingState
from tests.fixtures.index_wait import wait_for_chunks

pytestmark = pytest.mark.unit

_WAITING = IndexingState("waiting", "Waiting for search embeddings: ... [text.embed/not_ready]")


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class _Index:
    """Chunk counts per file, one scripted list per file (the last value repeats)."""

    def __init__(self, counts: dict[str, list[int]]) -> None:
        self._counts = {f: list(c) for f, c in counts.items()}
        self.calls = 0

    def count(self, file_uuid: str) -> int:
        self.calls += 1
        values = self._counts[file_uuid]
        return values.pop(0) if len(values) > 1 else values[0]


def _wait(counts, states, clock, **kw):
    """Run the wait; *states* is one dict, or a list consumed one entry per pass."""
    index = _Index(counts)
    passes = iter(states) if isinstance(states, list) else None

    def read(missing: list[str]) -> dict[str, IndexingState]:
        current = next(passes) if passes is not None else states
        return {f: current[f] for f in missing if f in current}

    result = wait_for_chunks(
        list(counts),
        count=index.count,
        states=read,
        clock=clock.monotonic,
        sleep=clock.sleep,
        **kw,
    )
    return result, index


def test_it_returns_the_counts_as_soon_as_chunks_exist():
    clock = _Clock()

    counts, _ = _wait(
        {"f-1": [0, 0, 4]},
        {"f-1": IndexingState("pending")},
        clock,
        deadline_s=60,
        poll_s=1,
    )

    assert counts == {"f-1": 4}
    assert clock.sleeps == [1, 1]


def test_indexed_files_return_their_counts_without_reading_task_states():
    def unexpected(_missing: list[str]) -> dict[str, IndexingState]:
        raise AssertionError("no file is missing, so no task state is needed")

    counts = wait_for_chunks(
        ["f-1", "f-2"],
        count={"f-1": 4, "f-2": 2}.__getitem__,
        states=unexpected,
        clock=_Clock().monotonic,
    )

    assert counts == {"f-1": 4, "f-2": 2}


def test_a_waiting_task_stops_the_wait_at_once_and_is_named():
    clock = _Clock()

    with pytest.raises(IndexingError, match=r"text\.embed/not_ready") as raised:
        _wait({"f-1": [0]}, {"f-1": _WAITING}, clock, deadline_s=3600, poll_s=1)

    assert "waiting" in str(raised.value)
    assert clock.now == 0, "one pass, not an hour of polling"


def test_a_failed_task_stops_the_wait_at_once_and_is_named():
    clock = _Clock()

    with pytest.raises(IndexingError, match=r"failed: boom"):
        _wait({"f-1": [0]}, {"f-1": IndexingState("failed", "boom")}, clock, deadline_s=3600)

    assert clock.now == 0


def test_an_indexing_error_fails_immediately_with_its_text_not_at_the_deadline():
    clock = _Clock()
    out_of_memory = IndexingState("pending", "Embedding server answered 503: out of memory")

    with pytest.raises(IndexingError, match="Embedding server answered 503: out of memory"):
        _wait(
            {"f-1": [0, 0]},
            [{"f-1": IndexingState("pending")}, {"f-1": out_of_memory}],
            clock,
            deadline_s=900,
            poll_s=1,
        )

    assert clock.now == 1, "it must not have waited toward the 900 s deadline"


def test_a_stuck_file_stops_the_wait_even_when_another_file_is_still_converging():
    clock = _Clock()

    with pytest.raises(IndexingError, match=r"f-2"):
        _wait(
            {"f-1": [0, 0, 5], "f-2": [0]},
            {"f-1": IndexingState("pending"), "f-2": _WAITING},
            clock,
            deadline_s=3600,
        )


def test_chunks_that_are_already_there_win_over_a_stale_error_from_an_earlier_attempt():
    clock = _Clock()

    counts, _ = _wait(
        {"f-1": [3]},
        {"f-1": IndexingState("failed", "an earlier attempt failed")},
        clock,
        deadline_s=60,
        poll_s=1,
    )

    assert counts == {"f-1": 3}


def test_the_deadline_message_names_each_missing_files_task_state_and_the_wait():
    clock = _Clock()

    with pytest.raises(IndexingError, match=r"1 of 2 .*no chunks after 3 s") as raised:
        _wait(
            {"f-1": [3], "f-2": [0]},
            {"f-2": IndexingState("pending")},
            clock,
            deadline_s=3,
            poll_s=1,
        )

    assert "f-2" in str(raised.value)
    assert "pending" in str(raised.value)
    assert "f-1" not in str(raised.value)


def test_a_file_with_no_task_row_is_named_at_the_deadline():
    clock = _Clock()

    with pytest.raises(IndexingError, match=r"no indexing task yet"):
        _wait({"f-1": [0]}, {"f-1": NO_TASK_YET}, clock, deadline_s=2, poll_s=1)


def test_a_count_that_cannot_be_read_is_not_taken_as_zero_chunks_forever():
    def broken(_file_uuid: str) -> int:
        raise ConnectionError("opensearch down")

    with pytest.raises(ConnectionError):
        wait_for_chunks(["f-1"], count=broken, clock=_Clock().monotonic, sleep=_Clock().sleep)


def test_states_come_from_the_latest_indexing_row(db_session, normal_user):
    file_uuid = uuid_pkg.uuid4()
    media = MediaFile(
        uuid=file_uuid,
        filename="w.wav",
        storage_path=f"media/test/{file_uuid}.wav",
        content_type="audio/wav",
        file_size=1,
        user_id=normal_user.id,
        status="completed",
    )
    db_session.add(media)
    db_session.commit()
    db_session.add(
        Task(
            id=f"iw-{uuid_pkg.uuid4()}",
            user_id=normal_user.id,
            media_file_id=media.id,
            task_type="search_indexing",
            status="waiting",
            error_message="Waiting for search embeddings: x [text.embed/not_ready]",
            updated_at=datetime.now(UTC),
        )
    )
    db_session.commit()

    class _Shared:
        """The test's session, which the helper must not close."""

        def __getattr__(self, name: str) -> object:
            return getattr(db_session, name)

        def close(self) -> None:
            return None

    with patch("app.db.base.SessionLocal", _Shared):
        states = index_wait.indexing_task_states([str(file_uuid), str(uuid_pkg.uuid4())])

    row = states[str(file_uuid)]
    assert row.status == "waiting"
    assert str(row).startswith("waiting: Waiting for search embeddings")
    assert row.stuck
    assert NO_TASK_YET in states.values()
    assert not NO_TASK_YET.stuck
