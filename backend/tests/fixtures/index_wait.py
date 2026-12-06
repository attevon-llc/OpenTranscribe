"""Wait for a file's search chunks, and stop the moment indexing is known to have failed.

The corpus-injection e2e fixtures indexed a file and then waited for its chunks to appear. When
indexing failed (the engine refused to embed, 2026-12) the chunks never came and the wait ran
to the test timeout, 900 s per test. :func:`wait_for_chunks` polls with a bounded deadline and
raises :class:`IndexingError` carrying the recorded error text as soon as one exists.

Where the error is recorded: ``index_transcript_search_task`` writes every failed attempt's text
to the ``Task`` row of type ``search_indexing`` (``error_message``), pending while it will
retry and failed once it will not. :func:`task_error_reader` reads that row.
"""

from __future__ import annotations

import time
from collections.abc import Callable

#: Default wait for chunks to become searchable after an indexing run that reported success.
DEFAULT_DEADLINE_S = 60.0
DEFAULT_POLL_S = 1.0


class IndexingError(AssertionError):
    """No chunks arrived: indexing failed (the message is its error text) or the wait ran out."""


def wait_for_chunks(
    count: Callable[[], int],
    last_error: Callable[[], str | None],
    *,
    deadline_s: float = DEFAULT_DEADLINE_S,
    poll_s: float = DEFAULT_POLL_S,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Poll until chunks exist; fail at once on an indexing error; fail at the deadline.

    Args:
        count: The number of chunks the index holds for the file now.
        last_error: The latest indexing error recorded for the file, or ``None``.
        deadline_s: How long to wait for chunks when no error is recorded.
        poll_s: Seconds between polls.
        clock: Monotonic seconds (injectable for tests).
        sleep: Pause (injectable for tests).

    Returns:
        The chunk count (at least 1).

    Raises:
        IndexingError: An error is recorded and no chunks exist, or the deadline passed.
    """
    started = clock()
    while True:
        found = count()
        if found > 0:
            return found
        error = last_error()
        if error:
            raise IndexingError(f"indexing failed, no chunks: {error}")
        waited = clock() - started
        if waited >= deadline_s:
            raise IndexingError(f"no chunks after {waited:g} s and no indexing error was recorded")
        sleep(poll_s)


def task_error_reader(engine, media_file_id: int) -> Callable[[], str | None]:
    """The latest ``search_indexing`` error text of a file, read through a short session."""
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from app.models.media import Task

    def read() -> str | None:
        with Session(engine) as db:
            return db.scalar(
                select(Task.error_message)
                .where(
                    Task.media_file_id == media_file_id,
                    Task.task_type == "search_indexing",
                    Task.error_message.is_not(None),
                )
                .order_by(Task.created_at.desc())
                .limit(1)
            )

    return read
