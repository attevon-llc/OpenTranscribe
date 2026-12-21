"""Wait until a freshly transcribed file is searchable, and say which step failed when not.

Search indexing is not part of transcription: it is a post-processing task the enrichment
fan-out queues after the file reaches ``completed`` (``app/tasks/transcription/enrich.py``),
on the embedding worker. A search right after completion can therefore find nothing for a
legitimate reason. Polling the search endpoint alone cannot tell three failures apart: the
indexing failed, the indexing is still pending or retrying, or the file is indexed and search
cannot find it. So the checks first wait for the file's own ``search_indexing`` state
(``GET /api/files/{uuid}/post-processing``, the same record the notification card reads) and
only then search, for a short window that covers the index refresh.

Imports nothing from ``conftest`` so the unit suite can load it
(``tests/unit/tooling/test_e2e_search_readiness.py``).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import pytest

#: The post-processing key and the states of ``app.core.enums.PostProcessingTask`` /
#: ``PostProcessingState``, spelled as the wire carries them.
SEARCH_INDEXING = "search_indexing"
INDEXED = "done"
ENDED_UNINDEXED = frozenset({"failed", "skipped"})

#: The indexer bulk-writes without a refresh, so its chunks become visible at the index's next
#: refresh (OpenSearch's default ``refresh_interval`` is 1 s; a search-idle shard refreshes on
#: the next search). Ten refreshes is ample, and a file still missing after that is not a delay.
VISIBLE_AFTER_INDEX_S = 10


def wait_for_search_index(
    session: Any,
    backend_url: str,
    file_uuid: str,
    *,
    timeout_s: float,
    poll_s: float = 2.0,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Return once the file's search indexing reports done; otherwise fail, naming its state.

    Args:
        session: An authenticated ``requests.Session`` (or anything with its ``get``).
        backend_url: The backend's base URL.
        file_uuid: The file to wait for.
        timeout_s: How long indexing may take before the wait fails.
        poll_s: Seconds between reads.
        clock: Monotonic clock (a stand-in in the unit tests).
        sleep: Sleep function (a stand-in in the unit tests).
    """
    url = f"{backend_url}/api/files/{file_uuid}/post-processing"
    start = clock()
    seen: list[str] = []
    last_state: str | None = None
    entry: dict[str, Any] | None = None
    while True:
        resp = session.get(url, timeout=15)
        if not resp.ok:
            pytest.fail(f"post-processing status unreadable: {resp.status_code} {resp.text[:300]}")
        entry = resp.json().get("tasks", {}).get(SEARCH_INDEXING)
        state = entry.get("state") if entry else None
        if state is not None and state != last_state:
            seen.append(f"{state} at {clock() - start:.0f}s")
            last_state = state
        if state == INDEXED:
            return
        if state in ENDED_UNINDEXED:
            pytest.fail(
                f"search indexing of {file_uuid} ended {state!r} (states seen: {seen}), so "
                "its words cannot be found; the celery-embedding-worker log says why"
            )
        if clock() - start >= timeout_s:
            break
        sleep(poll_s)

    if entry is None:
        pytest.fail(
            f"search indexing of {file_uuid} was never reported within {timeout_s:.0f}s: the "
            "post-transcript fan-out did not plan it, or its status expired"
        )
    pytest.fail(
        f"search indexing of {file_uuid} did not finish within {timeout_s:.0f}s (last state "
        f"{entry.get('state')!r}, states seen: {seen}). A Celery retry reports nothing, so a "
        "task held at 'started' failed at least once and is waiting to retry (an OpenSearch "
        "error, or an embedder that is not serving); the celery-embedding-worker log names it"
    )


def search_until_found(
    session: Any,
    backend_url: str,
    file_uuid: str,
    word: str,
    *,
    timeout_s: float = VISIBLE_AFTER_INDEX_S,
    poll_s: float = 1.0,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Search for ``word`` scoped to the file until a hit or the window ends.

    Call after :func:`wait_for_search_index`: the window only covers the index refresh.

    Returns:
        The first response body with a result, else the last one. The caller asserts on it.
    """
    start = clock()
    while True:
        resp = session.get(
            f"{backend_url}/api/search",
            params={"q": word, "file_uuid": file_uuid},
            timeout=20,
        )
        if not resp.ok:
            pytest.fail(f"search request failed: {resp.status_code} {resp.text[:300]}")
        body: dict[str, Any] = resp.json()
        if body.get("total_results", 0) > 0 or clock() - start >= timeout_s:
            return body
        sleep(poll_s)
