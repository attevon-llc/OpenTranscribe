"""Wait for files to reach the search index, and say why when they do not.

The one bounded wait every live-stack fixture uses before asserting on search or chat. Each pass
counts the files' chunks (OpenSearch directly, never ``/api/search``) and reads the latest
``search_indexing`` task row of each file still missing chunks. A row that is ``waiting`` (the
engine role it needs is not serving, ``app/services/engine_roles``) or ``failed``, or that
carries an error text from an attempt, cannot converge inside a test's budget, so the wait stops
at once with :class:`IndexingError` naming the row's state and message instead of sleeping out
its deadline (900 s per test when this wait did not exist). On a timeout the same states are in
the message. Count and task-state readers, clock and sleep are injectable for unit tests.

Where the state is recorded: ``index_transcript_search_task`` writes every failed attempt's text
to the file's ``Task`` row of type ``search_indexing`` (``error_message``): ``pending`` while it
will retry, ``failed`` once it will not, ``waiting`` while the engine role is not serving.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

#: Latest-row states that will not reach the index without outside help.
_STUCK = frozenset({"waiting", "failed"})

DEFAULT_DEADLINE_S = 60.0
DEFAULT_POLL_S = 1.0


class IndexingError(AssertionError):
    """No chunks arrived: indexing is stuck or failed (the message names why) or the wait ran out."""


@dataclass(frozen=True)
class IndexingState:
    """A file's latest ``search_indexing`` row, or what stands in for a missing one."""

    status: str
    error: str | None = None

    @property
    def stuck(self) -> bool:
        """True when waiting longer cannot help: waiting, failed, or an attempt left an error."""
        return self.status in _STUCK or bool(self.error)

    def __str__(self) -> str:
        return f"{self.status}: {self.error}" if self.error else self.status


NO_TASK_YET = IndexingState("no indexing task yet")


def indexing_task_states(file_uuids: list[str], *, engine=None) -> dict[str, IndexingState]:
    """Each file's latest ``search_indexing`` row, ``NO_TASK_YET`` where it has none.

    Args:
        file_uuids: The files to read.
        engine: A SQLAlchemy engine to read through; the app's ``SessionLocal`` when omitted.
    """
    from sqlalchemy.orm import Session

    from app.db.base import SessionLocal
    from app.models.media import MediaFile
    from app.models.media import Task

    states: dict[str, IndexingState] = {}
    db = Session(engine) if engine is not None else SessionLocal()
    try:
        for file_uuid in file_uuids:
            row = (
                db.query(Task.status, Task.error_message)
                .join(MediaFile, MediaFile.id == Task.media_file_id)
                .filter(MediaFile.uuid == file_uuid, Task.task_type == "search_indexing")
                .order_by(Task.updated_at.desc().nullslast(), Task.created_at.desc())
                .first()
            )
            states[file_uuid] = NO_TASK_YET if row is None else IndexingState(row[0], row[1])
    finally:
        db.close()
    return states


def opensearch_chunk_counter() -> Callable[[str], int]:
    """Counts a file's chunk-plane documents in the app's OpenSearch (refreshing first)."""
    from app.core.config import settings
    from app.services.opensearch_service import get_opensearch_client
    from app.services.search.plane_queries import chunk_plane_query

    client = get_opensearch_client()
    if client is None:
        raise AssertionError("OpenSearch client unavailable: cannot verify indexing")

    def count(file_uuid: str) -> int:
        client.indices.refresh(index=settings.OPENSEARCH_CHUNKS_INDEX)
        body = {"query": chunk_plane_query(file_uuid)}
        return int(client.count(index=settings.OPENSEARCH_CHUNKS_INDEX, body=body).get("count", 0))

    return count


def wait_for_chunks(
    file_uuids: list[str],
    *,
    count: Callable[[str], int] | None = None,
    states: Callable[[list[str]], dict[str, IndexingState]] = indexing_task_states,
    deadline_s: float = DEFAULT_DEADLINE_S,
    poll_s: float = DEFAULT_POLL_S,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, int]:
    """Poll until every file has chunks; fail at once on a stuck task; fail at the deadline.

    Args:
        file_uuids: The files that must be searchable.
        count: Chunks the index holds for one file now (the app's OpenSearch when omitted).
        states: Latest indexing row per file, read only for files still missing chunks.
        deadline_s: How long to wait when no task is stuck.
        poll_s: Seconds between passes.
        clock: Monotonic seconds (injectable for tests).
        sleep: Pause (injectable for tests).

    Returns:
        ``{file_uuid: chunk_count}``, every count above zero.

    Raises:
        IndexingError: A missing file's task is waiting, failed or carries an error, or the
            deadline passed; the message carries each missing file's task state.
    """
    counter = count if count is not None else opensearch_chunk_counter()
    started = clock()
    while True:
        counts = {file_uuid: counter(file_uuid) for file_uuid in file_uuids}
        missing = [f for f, n in counts.items() if n == 0]
        if not missing:
            return counts
        current = states(missing)
        stuck = {f: str(s) for f, s in current.items() if s.stuck}
        if stuck:
            raise IndexingError(
                f"indexing failed, no chunks for {len(stuck)} file(s) without outside help: {stuck}"
            )
        waited = clock() - started
        if waited >= deadline_s:
            raise IndexingError(
                f"{len(missing)} of {len(file_uuids)} file(s) had no chunks after "
                f"{waited:g} s; latest indexing task per file: "
                f"{ {f: str(s) for f, s in current.items()} }"
            )
        sleep(poll_s)
