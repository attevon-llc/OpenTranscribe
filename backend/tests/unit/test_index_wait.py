"""``tests.fixtures.index_wait.wait_for_chunks``: fail fast on an indexing error, never wait it out.

The e2e corpus fixtures used to wait the full test timeout (900 s) for chunks that an
indexing failure meant would never arrive. The decision logic is pinned here with a fake
clock and no stack.
"""

from __future__ import annotations

import pytest

from tests.fixtures.index_wait import IndexingError
from tests.fixtures.index_wait import wait_for_chunks

pytestmark = pytest.mark.unit


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _wait(counts, errors, clock, **kw):
    count_iter, error_iter = iter(counts), iter(errors)
    return wait_for_chunks(
        lambda: next(count_iter),
        lambda: next(error_iter),
        clock=clock.monotonic,
        sleep=clock.sleep,
        **kw,
    )


def test_it_returns_the_count_as_soon_as_chunks_exist():
    clock = _Clock()

    assert _wait([0, 0, 4], [None, None, None], clock, deadline_s=60, poll_s=1) == 4
    assert clock.sleeps == [1, 1]


def test_an_indexing_error_fails_immediately_with_its_text_not_at_the_deadline():
    clock = _Clock()

    with pytest.raises(IndexingError, match="Embedding server answered 503: out of memory"):
        _wait(
            [0, 0],
            [None, "Embedding server answered 503: out of memory"],
            clock,
            deadline_s=900,
            poll_s=1,
        )

    assert clock.now == 1, "it must not have waited toward the 900 s deadline"


def test_chunks_that_are_already_there_win_over_a_stale_error_from_an_earlier_attempt():
    clock = _Clock()

    assert _wait([3], ["an earlier attempt failed"], clock, deadline_s=60, poll_s=1) == 3


def test_the_deadline_message_names_the_last_error_seen_and_the_wait():
    clock = _Clock()

    with pytest.raises(IndexingError, match=r"no chunks after 3 s") as raised:
        _wait([0] * 10, [None] * 10, clock, deadline_s=3, poll_s=1)

    assert "no indexing error was recorded" in str(raised.value)


def test_a_count_that_cannot_be_read_is_not_taken_as_zero_chunks_forever():
    clock = _Clock()

    def broken() -> int:
        raise ConnectionError("opensearch down")

    with pytest.raises(ConnectionError):
        wait_for_chunks(broken, lambda: None, clock=clock.monotonic, sleep=clock.sleep)
