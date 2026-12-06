"""Wait for files to reach the search index, and say why when they do not.

The one bounded wait the live-stack fixtures use before asserting on search. It polls OpenSearch
directly (the thing that converges, never ``/api/search``) and, every pass, the files' latest
``search_indexing`` task rows in Postgres. A row that is ``waiting`` (the engine role it needs is
not serving, ``app/services/engine_roles``) or ``failed`` cannot converge inside a test's budget,
so the wait stops at once and names the row's state and message instead of sleeping out its
deadline and reporting only "never indexed". On a timeout the same states are in the message.
"""

from __future__ import annotations

import time

#: Latest-row states that will not reach the index without outside help.
_STUCK = frozenset({"waiting", "failed"})


def indexing_states(file_uuids: list[str]) -> dict[str, str]:
    """``{file_uuid: "<status>: <message>"}`` of each file's latest ``search_indexing`` row."""
    from app.db.base import SessionLocal
    from app.models.media import MediaFile
    from app.models.media import Task

    states: dict[str, str] = {}
    db = SessionLocal()
    try:
        for file_uuid in file_uuids:
            row = (
                db.query(Task.status, Task.error_message)
                .join(MediaFile, MediaFile.id == Task.media_file_id)
                .filter(MediaFile.uuid == file_uuid, Task.task_type == "search_indexing")
                .order_by(Task.updated_at.desc().nullslast(), Task.created_at.desc())
                .first()
            )
            states[file_uuid] = "no indexing task yet" if row is None else f"{row[0]}: {row[1]}"
    finally:
        db.close()
    return states


def wait_for_chunks_indexed(
    file_uuids: list[str], *, timeout: float, poll_s: float = 2.0
) -> dict[str, int]:
    """Poll until every file has transcript chunks; fail fast on a stuck indexing task.

    Args:
        file_uuids: The files that must be searchable.
        timeout: The ceiling in seconds (the loop returns on the first pass that sees them all).
        poll_s: Seconds between passes.

    Returns:
        ``{file_uuid: chunk_count}``, every count above zero.

    Raises:
        AssertionError: on the deadline, on a ``waiting`` / ``failed`` indexing row, or when no
            OpenSearch client is configured; the message carries each missing file's task state.
    """
    from app.core.config import settings
    from app.services.opensearch_service import get_opensearch_client
    from app.services.search.plane_queries import chunk_plane_query

    client = get_opensearch_client()
    if client is None:
        raise AssertionError("OpenSearch client unavailable: cannot verify indexing")

    deadline = time.monotonic() + timeout
    counts: dict[str, int] = {}
    while True:
        client.indices.refresh(index=settings.OPENSEARCH_CHUNKS_INDEX)
        counts = {
            file_uuid: int(
                client.count(
                    index=settings.OPENSEARCH_CHUNKS_INDEX,
                    body={"query": chunk_plane_query(file_uuid)},
                ).get("count", 0)
            )
            for file_uuid in file_uuids
        }
        missing = [f for f, n in counts.items() if n == 0]
        if not missing:
            return counts
        states = indexing_states(missing)
        stuck = {f: s for f, s in states.items() if s.split(":", 1)[0] in _STUCK}
        if stuck:
            raise AssertionError(
                f"{len(stuck)} file(s) will not be indexed without outside help: {stuck}"
            )
        if time.monotonic() >= deadline:
            raise AssertionError(
                f"{len(missing)} of {len(file_uuids)} file(s) were not indexed within "
                f"{timeout}s; latest indexing task per file: {states}"
            )
        # Pure index polling: there is no event to wait on, so the sleep is the poll interval.
        time.sleep(poll_s)
